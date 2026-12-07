"""Research module for QUANT-NEXT mechanism discovery."""

from .mechanism_spec import (
    MechanismSpec, MechanismStatus, MechanismHorizon,
    DataRequirement, FailureCondition
)
from .mechanism_registry import MechanismRegistry
from .causal_dedup import (
    CausalDeduplicator, CausalSource, CausalSourceType, ObservationLink
)
from .opportunity_registry import (
    OpportunityRegistry, OpportunityRecord, OpportunityOutcome
)
from .competition import (
    MechanismCompetitionEngine, MechanismVariant,
    CompetitionResult, CompetitionDimension
)

__all__ = [
    'MechanismSpec', 'MechanismStatus', 'MechanismHorizon',
    'DataRequirement', 'FailureCondition',
    'MechanismRegistry',
    'CausalDeduplicator', 'CausalSource', 'CausalSourceType', 'ObservationLink',
    'OpportunityRegistry', 'OpportunityRecord', 'OpportunityOutcome',
    'MechanismCompetitionEngine', 'MechanismVariant',
    'CompetitionResult', 'CompetitionDimension'
]
