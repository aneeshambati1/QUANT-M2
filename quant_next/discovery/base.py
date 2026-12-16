"""Abstract base class for discovery families.

Every discovery family MUST inherit from DiscoveryFamily and
implement all abstract methods. This ensures consistent integration
with the mechanism registry, opportunity registry, and evaluation
harness.
"""

from abc import ABC, abstractmethod
from datetime import date, datetime
from decimal import Decimal
from typing import List, Dict, Optional, Any, Tuple
from uuid import UUID
from dataclasses import dataclass, field
from enum import Enum
import logging

from quant_next.research.mechanism_spec import MechanismSpec, MechanismHorizon
from quant_next.research.opportunity_registry import OpportunityRecord, OpportunityOutcome
from quant_next.research.causal_dedup import CausalSourceType

logger = logging.getLogger(__name__)


def resolve_instrument_uuid(market_data: Dict[str, Any], symbol: str) -> Optional[UUID]:
    """Resolve a symbol through an explicit canonical instrument-ID map.

    Discovery data must carry instrument_ids={symbol: UUID|string} sourced
    from the PIT security master. No ticker-derived or process-random IDs are
    manufactured here. Missing identity returns None so the candidate is
    excluded rather than assigned a false identity.
    """
    instrument_ids = market_data.get("instrument_ids")
    if not isinstance(instrument_ids, dict):
        return None
    value = instrument_ids.get(symbol)
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return UUID(value.strip())
    except (ValueError, AttributeError):
        try:
            return UUID(hex=value.strip())
        except (ValueError, AttributeError):
            logger.warning("Invalid canonical instrument ID for %s", symbol)
            return None


class SignalStrength(Enum):
    """Strength classification for discovery signals."""
    WEAK = "weak"
    MODERATE = "moderate"
    STRONG = "strong"


@dataclass
class DiscoverySignal:
    """A single discovery signal from a family.
    
    Represents one potential opportunity identified by the family.
    Must include enough context for the evaluator to assess it
    without re-running discovery.
    """
    signal_id: UUID
    security_id: UUID
    family_name: str
    signal_date: date
    signal_strength: SignalStrength
    
    # Economic context
    thesis: str
    supporting_evidence: List[str]
    contradicting_evidence: List[str]
    bear_case: str
    
    # Quantitative attributes
    estimated_edge: Optional[Decimal] = None
    confidence_score: Optional[float] = None
    expected_horizon: MechanismHorizon = MechanismHorizon.MEDIUM_TERM
    
    # Execution context
    executability_notes: str = ""
    circuit_risk: bool = False
    liquidity_assessment: str = ""
    
    # Causal source
    causal_source_type: Optional[CausalSourceType] = None
    causal_entity_id: str = ""
    causal_event_date: Optional[datetime] = None
    
    # Metadata
    raw_features: Dict[str, Any] = field(default_factory=dict)
    
    def to_opportunity_record(self, mechanism_spec_id: UUID,
                             estimated_capacity: Decimal
                             ) -> OpportunityRecord:
        """Convert signal to opportunity registry record."""
        return OpportunityRecord(
            opportunity_id=self.signal_id,
            security_id=self.security_id,
            mechanism_spec_id=mechanism_spec_id,
            family=self.family_name,
            discovered_at=datetime.utcnow(),
            discovery_date=self.signal_date,
            thesis=self.thesis,
            supporting_evidence=self.supporting_evidence,
            contradicting_evidence=self.contradicting_evidence,
            bear_case=self.bear_case,
            expected_horizon=self.expected_horizon,
            estimated_capacity=estimated_capacity,
            estimated_edge=self.estimated_edge,
            confidence_score=self.confidence_score,
            executability_assessment=self.executability_notes,
            circuit_risk=self.circuit_risk,
            causal_source_id=None  # Set by registry after dedup linking
        )


class DiscoveryFamily(ABC):
    """Abstract base class for all discovery families.
    
    Subclasses must implement:
    - family_name: Unique identifier
    - get_mechanism_spec(): Complete mechanism specification
    - scan(): Generate signals for a given date
    - get_required_data_types(): Data dependencies
    
    The base class provides:
    - Automatic spec registration
    - Signal-to-opportunity conversion
    - Causal source creation
    - Logging and provenance
    """
    
    @property
    @abstractmethod
    def family_name(self) -> str:
        """Unique family identifier."""
        ...
    
    @abstractmethod
    def get_mechanism_spec(self) -> MechanismSpec:
        """Return the complete mechanism specification.
        
        Must pass MechanismSpec.validate_completeness() with no issues.
        """
        ...
    
    @abstractmethod
    def scan(self, scan_date: date,
            universe: List[UUID],
            market_data: Dict[str, Any],
            fundamental_data: Dict[str, Any],
            filing_data: Dict[str, Any]
            ) -> List[DiscoverySignal]:
        """Scan for opportunities on a given date.
        
        Args:
            scan_date: Date to scan (PIT — only data available on/before this date)
            universe: List of security IDs to scan
            market_data: Price/volume data accessor
            fundamental_data: Financial statement data accessor
            filing_data: Corporate filing data accessor
            
        Returns:
            List of DiscoverySignal objects
            
        CRITICAL: Must NOT use any data published after scan_date.
        """
        ...
    
    @abstractmethod
    def get_required_data_types(self) -> List[str]:
        """List required data types for this family.
        
        Used to check data availability before scanning.
        """
        ...
    
    def register_spec(self, registry) -> UUID:
        """Register this family's mechanism spec with the registry.
        
        Args:
            registry: MechanismRegistry instance
            
        Returns:
            spec_id
        """
        spec = self.get_mechanism_spec()
        issues = spec.validate_completeness()
        if issues:
            raise ValueError(
                f"Family {self.family_name} spec incomplete: {'; '.join(issues)}"
            )
        
        spec_id = registry.register(spec)
        logger.info(f"Registered spec for family {self.family_name}: {spec_id}")
        return spec_id
    
    def scan_and_record(self, scan_date: date,
                       universe: List[UUID],
                       market_data: Dict[str, Any],
                       fundamental_data: Dict[str, Any],
                       filing_data: Dict[str, Any],
                       mechanism_spec_id: UUID,
                       opportunity_registry,
                       causal_deduplicator,
                       estimated_capacity: Decimal = Decimal('5000000')
                       ) -> List[DiscoverySignal]:
        """Scan and automatically record opportunities.
        
        Convenience method that combines scan(), causal source
        registration, and opportunity recording.
        
        Returns:
            List of signals generated
        """
        signals = self.scan(
            scan_date, universe, market_data, fundamental_data, filing_data
        )
        
        for signal in signals:
            # Register causal source if provided
            if signal.causal_source_type and signal.causal_event_date:
                source_id = causal_deduplicator.register_source(
                    source_type=signal.causal_source_type,
                    entity_id=signal.causal_entity_id,
                    event_date=signal.causal_event_date,
                    description=f"{self.family_name}: {signal.thesis[:80]}"
                )
                
                # Convert to opportunity and register
                opp_record = signal.to_opportunity_record(
                    mechanism_spec_id, estimated_capacity
                )
                opp_id = opportunity_registry.register(opp_record)
                
                # Link observation to causal source
                causal_deduplicator.link_observation(
                    opp_id, source_id, self.family_name
                )
            else:
                # No causal source — still register opportunity
                opp_record = signal.to_opportunity_record(
                    mechanism_spec_id, estimated_capacity
                )
                opportunity_registry.register(opp_record)
        
        logger.info(
            f"Family {self.family_name} scan {scan_date}: "
            f"{len(signals)} signals generated"
        )
        
        return signals
