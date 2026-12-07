"""Central mechanism registry with lifecycle management.

The registry is the single source of truth for what mechanisms
exist, their current status, and their evidence history. No
mechanism can be evaluated, allocated capital, or retired without
going through this registry.
"""

from datetime import datetime
from typing import Dict, List, Optional, Tuple
from uuid import UUID
import json
import logging

from quant_next.research.mechanism_spec import (
    MechanismSpec, MechanismStatus, MechanismHorizon
)
from quant_next.evaluation.evidence_registry import (
    EvidenceRegistry, HypothesisStatus, EvidenceGrade
)

logger = logging.getLogger(__name__)


class MechanismRegistry:
    """Central registry for all trading mechanisms.
    
    Enforces:
    - Every mechanism has a complete spec before testing
    - Status transitions follow valid paths
    - Version history is preserved
    - Retirement is permanent (no zombie mechanisms)
    - Family-level deduplication
    """
    
    # Valid status transitions
    VALID_TRANSITIONS: Dict[MechanismStatus, set] = {
        MechanismStatus.PROPOSED: {MechanismStatus.BACKTESTING, MechanismStatus.REJECTED},
        MechanismStatus.BACKTESTING: {
            MechanismStatus.PAPER_TRADING, MechanismStatus.REJECTED,
            MechanismStatus.PROPOSED  # Back to proposed if backtest invalid
        },
        MechanismStatus.PAPER_TRADING: {
            MechanismStatus.VALIDATED, MechanismStatus.SUSPENDED,
            MechanismStatus.REJECTED
        },
        MechanismStatus.VALIDATED: {MechanismStatus.SUSPENDED, MechanismStatus.RETIRED},
        MechanismStatus.SUSPENDED: {
            MechanismStatus.VALIDATED, MechanismStatus.RETIRED,
            MechanismStatus.BACKTESTING  # Re-test after fix
        },
        MechanismStatus.RETIRED: set(),   # Terminal
        MechanismStatus.REJECTED: set(),  # Terminal
    }
    
    def __init__(self, evidence_registry: Optional[EvidenceRegistry] = None):
        self._specs: Dict[UUID, MechanismSpec] = {}
        self._version_history: Dict[UUID, List[MechanismSpec]] = {}
        self._family_index: Dict[str, List[UUID]] = {}
        self._evidence_registry = evidence_registry or EvidenceRegistry()
    
    def register(self, spec: MechanismSpec) -> UUID:
        """Register a new mechanism specification.
        
        Args:
            spec: Complete mechanism specification
            
        Returns:
            spec_id
            
        Raises:
            ValueError: If spec is incomplete or duplicate
        """
        # Validate completeness
        issues = spec.validate_completeness()
        if issues:
            raise ValueError(
                f"Incomplete mechanism spec '{spec.name}': "
                + "; ".join(issues)
            )
        
        # Compute and set content hash
        content_hash = spec.compute_hash()
        spec.content_hash = content_hash
        
        # Check for duplicates (same family + same hash)
        for existing in self._specs.values():
            if (existing.family == spec.family and 
                existing.content_hash == content_hash and
                existing.status not in {MechanismStatus.RETIRED, MechanismStatus.REJECTED}):
                raise ValueError(
                    f"Duplicate mechanism: {spec.name} matches existing "
                    f"{existing.name} in family {spec.family}"
                )
        
        # Register
        spec_id = spec.spec_id
        self._specs[spec_id] = spec
        self._version_history[spec_id] = [spec]
        
        # Update family index
        if spec.family not in self._family_index:
            self._family_index[spec.family] = []
        self._family_index[spec.family].append(spec_id)
        
        # Register hypothesis in evidence registry
        self._evidence_registry.register_hypothesis(
            title=f"[{spec.family}] {spec.name}",
            description=spec.hypothesis,
            economic_rationale=spec.counterparty,
            falsification_criteria=spec.validation_plan
        )
        
        logger.info(
            f"Registered mechanism: {spec.name} (id={spec_id}, "
            f"family={spec.family}, v{spec.version})"
        )
        
        return spec_id
    
    def update_status(self, spec_id: UUID, new_status: MechanismStatus,
                     reason: str = "", updated_by: str = "system") -> None:
        """Update mechanism status with validation.
        
        Args:
            spec_id: Mechanism to update
            new_status: Target status
            reason: Reason for transition
            updated_by: Who made the change
            
        Raises:
            KeyError: If spec not found
            ValueError: If transition is invalid
        """
        if spec_id not in self._specs:
            raise KeyError(f"Mechanism {spec_id} not found")
        
        current = self._specs[spec_id]
        valid_next = self.VALID_TRANSITIONS.get(current.status, set())
        
        if new_status not in valid_next:
            raise ValueError(
                f"Invalid transition for {current.name}: "
                f"{current.status.value} → {new_status.value}. "
                f"Valid: {[s.value for s in valid_next]}"
            )
        
        # Create updated spec (immutable pattern)
        updated = MechanismSpec(
            spec_id=current.spec_id,
            version=current.version + 1,
            name=current.name,
            family=current.family,
            status=new_status,
            hypothesis=current.hypothesis,
            counterparty=current.counterparty,
            horizon=current.horizon,
            data_requirements=current.data_requirements,
            failure_conditions=current.failure_conditions,
            entry_logic_description=current.entry_logic_description,
            exit_logic_description=current.exit_logic_description,
            sizing_approach=current.sizing_approach,
            execution_requirements=current.execution_requirements,
            capacity_estimate=current.capacity_estimate,
            expected_decay=current.expected_decay,
            validation_plan=current.validation_plan,
            baseline_comparison=current.baseline_comparison,
            evidence_grade=current.evidence_grade,
            created_at=current.created_at,
            updated_at=datetime.utcnow(),
            created_by=current.created_by,
            metadata={
                **current.metadata,
                'last_status_change': {
                    'from': current.status.value,
                    'to': new_status.value,
                    'reason': reason,
                    'changed_by': updated_by,
                    'changed_at': datetime.utcnow().isoformat()
                }
            },
            content_hash=current.content_hash
        )
        
        self._specs[spec_id] = updated
        self._version_history[spec_id].append(updated)
        
        logger.info(
            f"Mechanism {current.name}: {current.status.value} → "
            f"{new_status.value} ({reason})"
        )
    
    def get(self, spec_id: UUID) -> Optional[MechanismSpec]:
        """Get mechanism spec by ID."""
        return self._specs.get(spec_id)
    
    def get_by_family(self, family: str) -> List[MechanismSpec]:
        """Get all mechanisms in a family."""
        ids = self._family_index.get(family, [])
        return [self._specs[sid] for sid in ids if sid in self._specs]
    
    def get_active(self) -> List[MechanismSpec]:
        """Get all non-terminal mechanisms."""
        terminal = {MechanismStatus.RETIRED, MechanismStatus.REJECTED}
        return [s for s in self._specs.values() if s.status not in terminal]
    
    def get_validated(self) -> List[MechanismSpec]:
        """Get all validated mechanisms."""
        return [
            s for s in self._specs.values()
            if s.status == MechanismStatus.VALIDATED
        ]
    
    def get_by_horizon(self, horizon: MechanismHorizon) -> List[MechanismSpec]:
        """Get mechanisms by horizon category."""
        return [s for s in self._specs.values() if s.horizon == horizon]
    
    def get_version_history(self, spec_id: UUID) -> List[MechanismSpec]:
        """Get complete version history for a mechanism."""
        return self._version_history.get(spec_id, [])
    
    def get_families(self) -> List[str]:
        """Get all registered families."""
        return list(self._family_index.keys())
    
    def get_statistics(self) -> Dict:
        """Get registry statistics."""
        by_status = {}
        by_family = {}
        by_horizon = {}
        
        for spec in self._specs.values():
            status_key = spec.status.value
            by_status[status_key] = by_status.get(status_key, 0) + 1
            
            by_family[spec.family] = by_family.get(spec.family, 0) + 1
            by_horizon[spec.horizon.value] = by_horizon.get(spec.horizon.value, 0) + 1
        
        return {
            'total_mechanisms': len(self._specs),
            'by_status': by_status,
            'by_family': by_family,
            'by_horizon': by_horizon,
            'families': list(self._family_index.keys())
        }
    
    def export(self, filepath: str) -> None:
        """Export entire registry to JSON."""
        data = {
            'exported_at': datetime.utcnow().isoformat(),
            'statistics': self.get_statistics(),
            'mechanisms': {
                str(sid): spec.to_dict()
                for sid, spec in self._specs.items()
            }
        }
        with open(filepath, 'w') as f:
            json.dump(data, f, indent=2, default=str)
        logger.info(f"Exported registry ({len(self._specs)} mechanisms) to {filepath}")
