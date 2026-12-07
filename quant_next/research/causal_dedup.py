"""Causal-source deduplication for discovery families.

Multiple discovery families may observe the SAME underlying event.
For example, an earnings announcement triggers:
- F1 (disclosure flow) via the filing timestamp
- F4 (fundamental inflection) via the earnings numbers
- F5 (cross-sectional residual) via the price reaction

These are NOT independent confirmations. They are correlated
observations of one causal source. Treating them as independent
inflates confidence and creates false diversification.

This module tracks causal sources and enables proper
deduplication and dependence-aware evaluation.
"""

from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import logging

logger = logging.getLogger(__name__)


class CausalSourceType(Enum):
    """Types of causal sources."""
    CORPORATE_FILING = "corporate_filing"
    EARNINGS_RELEASE = "earnings_release"
    OWNERSHIP_CHANGE = "ownership_change"
    INDEX_REBALANCE = "index_rebalance"
    SURVEILLANCE_CHANGE = "surveillance_change"
    MACRO_EVENT = "macro_event"
    SECTOR_SHOCK = "sector_shock"
    PRICE_PATTERN = "price_pattern"      # Endogenous, no external cause
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CausalSource:
    """Identifies a unique causal event.
    
    Two observations sharing the same CausalSource are NOT
    independent evidence, regardless of how many families
    detected them.
    """
    source_id: UUID
    source_type: CausalSourceType
    entity_id: str              # ISIN, index code, etc.
    event_date: datetime
    description: str
    fingerprint: str            # Deterministic hash for matching
    
    @staticmethod
    def create_fingerprint(source_type: CausalSourceType,
                          entity_id: str,
                          event_date: datetime,
                          extra: str = "") -> str:
        """Create deterministic fingerprint for source matching."""
        raw = f"{source_type.value}|{entity_id}|{event_date.isoformat()}|{extra}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class ObservationLink:
    """Links an observation (candidate opportunity) to its causal source."""
    observation_id: UUID
    source_id: UUID
    family: str
    linked_at: datetime = field(default_factory=datetime.utcnow)


class CausalDeduplicator:
    """Track and deduplicate observations by causal source.
    
    Usage:
        1. When a discovery family generates a candidate, register
           its causal source via `register_source()`
        2. Link the candidate to the source via `link_observation()`
        3. Before evaluating candidates, call `get_independent_groups()`
           to identify which candidates share causal sources
        4. In evaluation, treat each group as ONE observation, not N
    """
    
    def __init__(self):
        self._sources: Dict[UUID, CausalSource] = {}
        self._fingerprint_index: Dict[str, UUID] = {}  # fingerprint -> source_id
        self._links: List[ObservationLink] = []
        self._obs_to_source: Dict[UUID, UUID] = {}
        self._source_to_obs: Dict[UUID, List[UUID]] = {}
    
    def register_source(self, source_type: CausalSourceType,
                       entity_id: str, event_date: datetime,
                       description: str = "",
                       extra_fingerprint: str = "") -> UUID:
        """Register a causal source, deduplicating by fingerprint.
        
        If an identical source already exists, returns the existing ID.
        
        Returns:
            source_id (new or existing)
        """
        fp = CausalSource.create_fingerprint(
            source_type, entity_id, event_date, extra_fingerprint
        )
        
        # Check for existing source with same fingerprint
        if fp in self._fingerprint_index:
            existing_id = self._fingerprint_index[fp]
            logger.debug(f"Causal source already registered: {fp}")
            return existing_id
        
        source_id = uuid4()
        source = CausalSource(
            source_id=source_id,
            source_type=source_type,
            entity_id=entity_id,
            event_date=event_date,
            description=description,
            fingerprint=fp
        )
        
        self._sources[source_id] = source
        self._fingerprint_index[fp] = source_id
        self._source_to_obs[source_id] = []
        
        logger.info(
            f"Registered causal source: {source_type.value} | "
            f"{entity_id} | {event_date.date()} ({fp})"
        )
        
        return source_id
    
    def link_observation(self, observation_id: UUID,
                        source_id: UUID, family: str) -> None:
        """Link an observation to its causal source.
        
        Args:
            observation_id: Candidate opportunity ID
            source_id: Causal source ID from register_source()
            family: Discovery family that generated this observation
        """
        if source_id not in self._sources:
            raise KeyError(f"Causal source {source_id} not registered")
        
        link = ObservationLink(
            observation_id=observation_id,
            source_id=source_id,
            family=family
        )
        
        self._links.append(link)
        self._obs_to_source[observation_id] = source_id
        
        if source_id not in self._source_to_obs:
            self._source_to_obs[source_id] = []
        self._source_to_obs[source_id].append(observation_id)
    
    def get_causal_source(self, observation_id: UUID) -> Optional[CausalSource]:
        """Get the causal source for an observation."""
        source_id = self._obs_to_source.get(observation_id)
        if source_id:
            return self._sources.get(source_id)
        return None
    
    def get_sibling_observations(self, observation_id: UUID) -> List[UUID]:
        """Get other observations sharing the same causal source.
        
        These are NOT independent confirmations.
        """
        source_id = self._obs_to_source.get(observation_id)
        if not source_id:
            return []
        
        siblings = self._source_to_obs.get(source_id, [])
        return [oid for oid in siblings if oid != observation_id]
    
    def get_independent_groups(self, observation_ids: List[UUID]
                              ) -> List[List[UUID]]:
        """Group observations by causal source.
        
        Each group represents ONE independent piece of evidence,
        even if multiple families observed it.
        
        Returns:
            List of groups, where each group contains observation IDs
            sharing a causal source. Singletons are truly independent.
        """
        # Build groups
        groups: Dict[Optional[UUID], List[UUID]] = {}
        
        for obs_id in observation_ids:
            source_id = self._obs_to_source.get(obs_id)
            if source_id not in groups:
                groups[source_id] = []
            groups[source_id].append(obs_id)
        
        return list(groups.values())
    
    def count_independent_evidence(self, observation_ids: List[UUID]) -> int:
        """Count truly independent pieces of evidence.
        
        This is the correct denominator for confidence calculations,
        NOT len(observation_ids).
        """
        groups = self.get_independent_groups(observation_ids)
        return len(groups)
    
    def get_multi_family_sources(self) -> List[Tuple[CausalSource, List[str]]]:
        """Find causal sources observed by multiple families.
        
        These are the cases where naive counting would overstate
        confirmation.
        """
        result = []
        for source_id, obs_ids in self._source_to_obs.items():
            if len(obs_ids) > 1:
                families = []
                for link in self._links:
                    if link.observation_id in obs_ids:
                        families.append(link.family)
                result.append((self._sources[source_id], families))
        return result
    
    def get_statistics(self) -> Dict:
        """Get deduplication statistics."""
        total_obs = len(self._obs_to_source)
        total_sources = len(self._sources)
        multi_family = len(self.get_multi_family_sources())
        
        return {
            'total_observations': total_obs,
            'unique_causal_sources': total_sources,
            'multi_family_sources': multi_family,
            'independence_ratio': (
                total_sources / total_obs if total_obs > 0 else 1.0
            ),
            'sources_by_type': {
                st.value: sum(
                    1 for s in self._sources.values() if s.source_type == st
                )
                for st in CausalSourceType
            }
        }
