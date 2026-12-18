"""Experiment manifest for reproducibility."""

from datetime import datetime
from typing import Dict, Any, Optional, List
from uuid import UUID, uuid4
from dataclasses import dataclass, field, asdict
import json
import hashlib
import logging

logger = logging.getLogger(__name__)


@dataclass
class ExperimentManifest:
    """Immutable manifest capturing complete experiment configuration.
    
    Every experiment must have a manifest. Re-running an experiment
    with the same manifest should produce identical results.
    
    Attributes:
        manifest_id: Unique identifier
        experiment_name: Human-readable name
        created_at: Creation timestamp
        code_version: Git commit hash or version string
        data_snapshot_id: Identifier for data version used
        config_hash: Hash of configuration
        dependencies: Package versions
        parameters: Experiment parameters
        random_seeds: All random seeds used
        model_versions: Versions of any models used
        cost_assumptions: Cost model parameters
        tax_assumptions: Tax model parameters
        execution_assumptions: Execution model parameters
        hypothesis: Pre-registered hypothesis (if applicable)
        notes: Additional notes
    """
    manifest_id: UUID = field(default_factory=uuid4)
    experiment_name: str = ""
    created_at: datetime = field(default_factory=datetime.utcnow)
    code_version: str = ""
    data_snapshot_id: str = ""
    config_hash: str = ""
    dependencies: Dict[str, str] = field(default_factory=dict)
    parameters: Dict[str, Any] = field(default_factory=dict)
    random_seeds: Dict[str, int] = field(default_factory=dict)
    model_versions: Dict[str, str] = field(default_factory=dict)
    cost_assumptions: Dict[str, Any] = field(default_factory=dict)
    tax_assumptions: Dict[str, Any] = field(default_factory=dict)
    execution_assumptions: Dict[str, Any] = field(default_factory=dict)
    hypothesis: Optional[str] = None
    notes: str = ""
    
    def compute_hash(self) -> str:
        """Compute deterministic hash of manifest contents.
        
        Used to verify manifest integrity and detect tampering.
        """
        # Exclude manifest_id and created_at from hash
        data = {
            'experiment_name': self.experiment_name,
            'code_version': self.code_version,
            'data_snapshot_id': self.data_snapshot_id,
            'dependencies': self.dependencies,
            'parameters': self.parameters,
            'random_seeds': self.random_seeds,
            'model_versions': self.model_versions,
            'cost_assumptions': self.cost_assumptions,
            'tax_assumptions': self.tax_assumptions,
            'execution_assumptions': self.execution_assumptions,
            'hypothesis': self.hypothesis
        }
        
        serialized = json.dumps(data, sort_keys=True, default=str)
        return hashlib.sha256(serialized.encode()).hexdigest()
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        result = asdict(self)
        result['manifest_id'] = str(self.manifest_id)
        result['created_at'] = self.created_at.isoformat()
        result['content_hash'] = self.compute_hash()
        return result
    
    def to_json(self, indent: int = 2) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_dict(), indent=indent, default=str)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'ExperimentManifest':
        """Deserialize from dictionary."""
        return cls(
            manifest_id=UUID(data['manifest_id']),
            experiment_name=data.get('experiment_name', ''),
            created_at=datetime.fromisoformat(data['created_at']),
            code_version=data.get('code_version', ''),
            data_snapshot_id=data.get('data_snapshot_id', ''),
            config_hash=data.get('config_hash', ''),
            dependencies=data.get('dependencies', {}),
            parameters=data.get('parameters', {}),
            random_seeds=data.get('random_seeds', {}),
            model_versions=data.get('model_versions', {}),
            cost_assumptions=data.get('cost_assumptions', {}),
            tax_assumptions=data.get('tax_assumptions', {}),
            execution_assumptions=data.get('execution_assumptions', {}),
            hypothesis=data.get('hypothesis'),
            notes=data.get('notes', '')
        )
    
    @classmethod
    def from_json(cls, json_str: str) -> 'ExperimentManifest':
        """Deserialize from JSON string."""
        data = json.loads(json_str)
        return cls.from_dict(data)
    
    def save(self, filepath: str) -> None:
        """Save manifest to file."""
        with open(filepath, 'w') as f:
            f.write(self.to_json())
        logger.info(f"Saved manifest {self.manifest_id} to {filepath}")
    
    @classmethod
    def load(cls, filepath: str) -> 'ExperimentManifest':
        """Load manifest from file."""
        with open(filepath, 'r') as f:
            return cls.from_json(f.read())
    
    def verify_integrity(self) -> bool:
        """Verify manifest hasn't been tampered with."""
        expected_hash = self.config_hash
        if not isinstance(expected_hash, str) or not expected_hash:
            logger.error("Manifest integrity check failed: config_hash is missing")
            return False
        
        computed_hash = self.compute_hash()
        if computed_hash != expected_hash:
            logger.error(
                f"Manifest integrity check failed: "
                f"expected {expected_hash[:16]}..., got {computed_hash[:16]}..."
            )
            return False
        
        return True


class ManifestBuilder:
    """Builder for constructing experiment manifests.
    
    Provides a fluent interface for building manifests incrementally.
    """
    
    def __init__(self, experiment_name: str):
        self._manifest = ExperimentManifest(experiment_name=experiment_name)
    
    def with_code_version(self, version: str) -> 'ManifestBuilder':
        """Set code version."""
        self._manifest.code_version = version
        return self
    
    def with_data_snapshot(self, snapshot_id: str) -> 'ManifestBuilder':
        """Set data snapshot identifier."""
        self._manifest.data_snapshot_id = snapshot_id
        return self
    
    def with_parameters(self, params: Dict[str, Any]) -> 'ManifestBuilder':
        """Set experiment parameters."""
        self._manifest.parameters = params
        return self
    
    def with_random_seed(self, name: str, seed: int) -> 'ManifestBuilder':
        """Add a random seed."""
        self._manifest.random_seeds[name] = seed
        return self
    
    def with_dependencies(self, deps: Dict[str, str]) -> 'ManifestBuilder':
        """Set package dependencies."""
        self._manifest.dependencies = deps
        return self
    
    def with_cost_assumptions(self, costs: Dict[str, Any]) -> 'ManifestBuilder':
        """Set cost model assumptions."""
        self._manifest.cost_assumptions = costs
        return self
    
    def with_tax_assumptions(self, taxes: Dict[str, Any]) -> 'ManifestBuilder':
        """Set tax model assumptions."""
        self._manifest.tax_assumptions = taxes
        return self
    
    def with_hypothesis(self, hypothesis: str) -> 'ManifestBuilder':
        """Set pre-registered hypothesis."""
        self._manifest.hypothesis = hypothesis
        return self
    
    def with_notes(self, notes: str) -> 'ManifestBuilder':
        """Add notes."""
        self._manifest.notes = notes
        return self
    
    def build(self) -> ExperimentManifest:
        """Build the final manifest."""
        self._manifest.config_hash = self._manifest.compute_hash()
        return self._manifest
