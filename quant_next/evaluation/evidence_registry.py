"""Evidence registry for tracking research."""

from datetime import datetime
from typing import Dict, List, Optional, Any
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import json
import logging

from quant_next.evaluation.experiment_manifest import ExperimentManifest

logger = logging.getLogger(__name__)


class HypothesisStatus(Enum):
    """Status of a research hypothesis."""
    PROPOSED = "proposed"
    TESTING = "testing"
    VALIDATED = "validated"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"
    DEPRECATED = "deprecated"


class EvidenceGrade(Enum):
    """Grade of evidence supporting a claim."""
    MATHEMATICAL = "mathematical"      # Proven by derivation
    VERIFIED_LEGAL = "verified_legal"  # Verified from primary source
    EMPIRICAL = "empirical"           # Supported by measurement
    HYPOTHESIS = "hypothesis"         # Plausible but untested
    UNRESOLVED = "unresolved"         # Insufficient evidence


@dataclass
class HypothesisRecord:
    """Record of a research hypothesis.
    
    Tracks the complete lifecycle from proposal to validation/rejection.
    """
    hypothesis_id: UUID
    title: str
    description: str
    status: HypothesisStatus
    created_at: datetime
    updated_at: datetime
    economic_rationale: str = ""
    counterparty: str = ""
    required_data: List[str] = field(default_factory=list)
    falsification_criteria: str = ""
    related_experiment_ids: List[UUID] = field(default_factory=list)
    evidence_grade: EvidenceGrade = EvidenceGrade.HYPOTHESIS
    rejection_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'hypothesis_id': str(self.hypothesis_id),
            'title': self.title,
            'description': self.description,
            'status': self.status.value,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
            'economic_rationale': self.economic_rationale,
            'counterparty': self.counterparty,
            'required_data': self.required_data,
            'falsification_criteria': self.falsification_criteria,
            'related_experiment_ids': [str(eid) for eid in self.related_experiment_ids],
            'evidence_grade': self.evidence_grade.value,
            'rejection_reason': self.rejection_reason,
            'metadata': self.metadata
        }


@dataclass
class ExperimentRecord:
    """Record of a completed experiment.
    
    Links manifest to results and conclusions.
    """
    experiment_id: UUID
    manifest_id: UUID
    hypothesis_id: Optional[UUID]
    completed_at: datetime
    results_summary: Dict[str, Any]
    conclusion: str
    passed_promotion_gate: bool
    promotion_reason: Optional[str] = None
    trial_number: int = 1  # For multiple-testing correction
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'experiment_id': str(self.experiment_id),
            'manifest_id': str(self.manifest_id),
            'hypothesis_id': str(self.hypothesis_id) if self.hypothesis_id else None,
            'completed_at': self.completed_at.isoformat(),
            'results_summary': self.results_summary,
            'conclusion': self.conclusion,
            'passed_promotion_gate': self.passed_promotion_gate,
            'promotion_reason': self.promotion_reason,
            'trial_number': self.trial_number
        }


class EvidenceRegistry:
    """Central registry for all research evidence.
    
    Maintains complete history of:
    - Proposed hypotheses
    - Conducted experiments
    - Results and conclusions
    - Promotion/rejection decisions
    
    This registry enables:
    - Multiple-testing correction (knowing total trials)
    - Avoiding repeated failed experiments
    - Audit trail of all research decisions
    """
    
    def __init__(self):
        self._hypotheses: Dict[UUID, HypothesisRecord] = {}
        self._experiments: Dict[UUID, ExperimentRecord] = {}
        self._manifests: Dict[UUID, ExperimentManifest] = {}
        self._trial_counter: int = 0
    
    def register_hypothesis(self, title: str, description: str,
                           economic_rationale: str = "",
                           counterparty: str = "",
                           falsification_criteria: str = "") -> UUID:
        """Register a new hypothesis.
        
        Args:
            title: Short title
            description: Detailed description
            economic_rationale: Why this should work
            counterparty: Who loses money and why
            falsification_criteria: How to prove it wrong
            
        Returns:
            Hypothesis ID
        """
        hyp_id = uuid4()
        now = datetime.utcnow()
        
        record = HypothesisRecord(
            hypothesis_id=hyp_id,
            title=title,
            description=description,
            status=HypothesisStatus.PROPOSED,
            created_at=now,
            updated_at=now,
            economic_rationale=economic_rationale,
            counterparty=counterparty,
            falsification_criteria=falsification_criteria
        )
        
        self._hypotheses[hyp_id] = record
        logger.info(f"Registered hypothesis: {title} ({hyp_id})")
        
        return hyp_id
    
    def update_hypothesis_status(self, hypothesis_id: UUID,
                                status: HypothesisStatus,
                                rejection_reason: Optional[str] = None) -> None:
        """Update hypothesis status."""
        if hypothesis_id not in self._hypotheses:
            raise KeyError(f"Hypothesis {hypothesis_id} not found")
        
        record = self._hypotheses[hypothesis_id]
        record.status = status
        record.updated_at = datetime.utcnow()
        
        if rejection_reason:
            record.rejection_reason = rejection_reason
        
        logger.info(f"Hypothesis {hypothesis_id} -> {status.value}")
    
    def register_experiment(self, manifest: ExperimentManifest,
                           hypothesis_id: Optional[UUID],
                           results_summary: Dict[str, Any],
                           conclusion: str,
                           passed_promotion_gate: bool,
                           promotion_reason: Optional[str] = None) -> UUID:
        """Register a completed experiment.
        
        Args:
            manifest: Experiment manifest
            hypothesis_id: Related hypothesis (if any)
            results_summary: Key results
            conclusion: Overall conclusion
            passed_promotion_gate: Whether it passed promotion criteria
            promotion_reason: Reason for promotion/rejection
            
        Returns:
            Experiment ID
        """
        exp_id = uuid4()
        self._trial_counter += 1
        
        # Store manifest
        self._manifests[manifest.manifest_id] = manifest
        
        # Create experiment record
        record = ExperimentRecord(
            experiment_id=exp_id,
            manifest_id=manifest.manifest_id,
            hypothesis_id=hypothesis_id,
            completed_at=datetime.utcnow(),
            results_summary=results_summary,
            conclusion=conclusion,
            passed_promotion_gate=passed_promotion_gate,
            promotion_reason=promotion_reason,
            trial_number=self._trial_counter
        )
        
        self._experiments[exp_id] = record
        
        # Link to hypothesis
        if hypothesis_id and hypothesis_id in self._hypotheses:
            self._hypotheses[hypothesis_id].related_experiment_ids.append(exp_id)
            self._hypotheses[hypothesis_id].updated_at = datetime.utcnow()
        
        logger.info(
            f"Registered experiment #{self._trial_counter}: "
            f"{manifest.experiment_name} (passed={passed_promotion_gate})"
        )
        
        return exp_id
    
    def get_total_trials(self) -> int:
        """Get total number of trials conducted.
        
        Critical for multiple-testing correction.
        """
        return self._trial_counter
    
    def get_hypothesis(self, hypothesis_id: UUID) -> Optional[HypothesisRecord]:
        """Get hypothesis by ID."""
        return self._hypotheses.get(hypothesis_id)
    
    def get_experiment(self, experiment_id: UUID) -> Optional[ExperimentRecord]:
        """Get experiment by ID."""
        return self._experiments.get(experiment_id)
    
    def get_experiments_for_hypothesis(self, hypothesis_id: UUID) -> List[ExperimentRecord]:
        """Get all experiments for a hypothesis."""
        hyp = self._hypotheses.get(hypothesis_id)
        if not hyp:
            return []
        
        return [
            self._experiments[eid]
            for eid in hyp.related_experiment_ids
            if eid in self._experiments
        ]
    
    def get_passed_experiments(self) -> List[ExperimentRecord]:
        """Get all experiments that passed promotion gate."""
        return [e for e in self._experiments.values() if e.passed_promotion_gate]
    
    def get_failed_experiments(self) -> List[ExperimentRecord]:
        """Get all experiments that failed promotion gate."""
        return [e for e in self._experiments.values() if not e.passed_promotion_gate]
    
    def search_hypotheses(self, status: Optional[HypothesisStatus] = None,
                         keyword: Optional[str] = None) -> List[HypothesisRecord]:
        """Search hypotheses by status or keyword."""
        results = list(self._hypotheses.values())
        
        if status:
            results = [h for h in results if h.status == status]
        
        if keyword:
            keyword_lower = keyword.lower()
            results = [
                h for h in results
                if keyword_lower in h.title.lower() or 
                   keyword_lower in h.description.lower()
            ]
        
        return results
    
    def export_registry(self, filepath: str) -> None:
        """Export entire registry to JSON."""
        data = {
            'exported_at': datetime.utcnow().isoformat(),
            'total_trials': self._trial_counter,
            'hypotheses': {str(k): v.to_dict() for k, v in self._hypotheses.items()},
            'experiments': {str(k): v.to_dict() for k, v in self._experiments.items()}
        }
        
        with open(filepath, 'w') as f:
            json.dump(data, f, indent=2, default=str)
        
        logger.info(f"Exported registry to {filepath}")
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get registry statistics."""
        hyp_by_status = {}
        for h in self._hypotheses.values():
            status = h.status.value
            hyp_by_status[status] = hyp_by_status.get(status, 0) + 1
        
        return {
            'total_hypotheses': len(self._hypotheses),
            'total_experiments': len(self._experiments),
            'total_trials': self._trial_counter,
            'hypotheses_by_status': hyp_by_status,
            'experiments_passed': len(self.get_passed_experiments()),
            'experiments_failed': len(self.get_failed_experiments()),
            'pass_rate': (
                len(self.get_passed_experiments()) / len(self._experiments)
                if self._experiments else 0.0
            )
        }
