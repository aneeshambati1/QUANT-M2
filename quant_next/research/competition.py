"""Bounded mechanism competition framework.

For each opportunity, multiple mechanisms may propose different
ways to monetize it. This framework manages the bounded search
over entry timing × entry policy × holding/exit × sizing ×
execution combinations.

Key principles:
- Search space is pre-registered and bounded
- Every tested combination is logged (including failures)
- No post-hoc expansion of the search grid
- Right-tail is a payoff characteristic, not a separate family
"""

from datetime import datetime
from typing import Dict, List, Optional, Tuple, Any
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import logging

from quant_next.research.mechanism_spec import MechanismSpec

logger = logging.getLogger(__name__)


class CompetitionDimension(Enum):
    """Dimensions of mechanism competition."""
    ENTRY_TIMING = "entry_timing"
    ENTRY_POLICY = "entry_policy"
    HOLDING_EXIT = "holding_exit"
    SIZING = "sizing"
    EXECUTION = "execution"


@dataclass(frozen=True)
class MechanismVariant:
    """A specific configuration of a mechanism.
    
    Represents one cell in the bounded search grid.
    """
    variant_id: UUID
    spec_id: UUID
    dimension_values: Dict[CompetitionDimension, str]
    description: str = ""
    
    def to_key(self) -> str:
        """Deterministic key for deduplication."""
        parts = [str(self.spec_id)]
        for dim in sorted(CompetitionDimension, key=lambda d: d.value):
            val = self.dimension_values.get(dim, "default")
            parts.append(f"{dim.value}={val}")
        return "|".join(parts)


@dataclass
class CompetitionResult:
    """Result of testing one mechanism variant."""
    variant_id: UUID
    spec_id: UUID
    tested_at: datetime
    num_trades: int
    net_return: float
    sharpe: float
    max_drawdown: float
    win_rate: float
    passed_gate: bool
    gate_reason: str
    metadata: Dict[str, Any] = field(default_factory=dict)


class MechanismCompetitionEngine:
    """Manage bounded competition between mechanism variants.
    
    The search grid is defined BEFORE testing begins. Expanding
    the grid after seeing results is forbidden (multiple testing).
    """
    
    # Default grid dimensions (can be overridden per mechanism)
    DEFAULT_GRID: Dict[CompetitionDimension, List[str]] = {
        CompetitionDimension.ENTRY_TIMING: ["immediate", "pullback", "confirmation"],
        CompetitionDimension.ENTRY_POLICY: ["limit_at_touch", "limit_inside", "market_open"],
        CompetitionDimension.HOLDING_EXIT: ["fixed_horizon", "trailing_stop", "thesis_invalidation"],
        CompetitionDimension.SIZING: ["equal_weight", "vol_scaled", "kelly_fraction"],
        CompetitionDimension.EXECUTION: ["passive_limit", "twap_slice", "vwap_slice"],
    }
    
    def __init__(self):
        self._variants: Dict[UUID, MechanismVariant] = {}
        self._results: Dict[UUID, CompetitionResult] = {}
        self._variant_keys: Dict[str, UUID] = {}  # key -> variant_id (dedup)
        self._grid_definitions: Dict[UUID, Dict[CompetitionDimension, List[str]]] = {}
    
    def define_grid(self, spec_id: UUID,
                   custom_grid: Optional[Dict[CompetitionDimension, List[str]]] = None
                   ) -> int:
        """Define the search grid for a mechanism.
        
        Must be called BEFORE any variants are generated.
        
        Args:
            spec_id: Mechanism spec ID
            custom_grid: Optional custom grid (uses default if None)
            
        Returns:
            Total number of variant combinations
        """
        grid = custom_grid or self.DEFAULT_GRID
        self._grid_definitions[spec_id] = grid
        
        # Calculate total combinations
        total = 1
        for dim_values in grid.values():
            total *= len(dim_values)
        
        logger.info(
            f"Defined grid for {spec_id}: {total} combinations "
            f"across {len(grid)} dimensions"
        )
        
        return total
    
    def generate_variants(self, spec_id: UUID) -> List[MechanismVariant]:
        """Generate all variants from the defined grid.
        
        Args:
            spec_id: Mechanism spec ID
            
        Returns:
            List of all variant configurations
        """
        if spec_id not in self._grid_definitions:
            raise KeyError(f"No grid defined for {spec_id}. Call define_grid() first.")
        
        grid = self._grid_definitions[spec_id]
        variants = []
        
        # Generate cartesian product
        dims = list(grid.keys())
        values_lists = [grid[d] for d in dims]
        
        def _recurse(idx: int, current: Dict[CompetitionDimension, str]):
            if idx == len(dims):
                variant = MechanismVariant(
                    variant_id=uuid4(),
                    spec_id=spec_id,
                    dimension_values=dict(current),
                    description=" | ".join(f"{d.value}={v}" for d, v in current.items())
                )
                
                # Dedup check
                key = variant.to_key()
                if key not in self._variant_keys:
                    self._variant_keys[key] = variant.variant_id
                    self._variants[variant.variant_id] = variant
                    variants.append(variant)
                return
            
            dim = dims[idx]
            for val in values_lists[idx]:
                current[dim] = val
                _recurse(idx + 1, current)
        
        _recurse(0, {})
        
        logger.info(f"Generated {len(variants)} variants for {spec_id}")
        return variants
    
    def record_result(self, result: CompetitionResult) -> None:
        """Record the result of testing a variant."""
        self._results[result.variant_id] = result
        
        status = "PASSED" if result.passed_gate else "FAILED"
        logger.debug(
            f"Variant {result.variant_id}: {status} "
            f"(Sharpe={result.sharpe:.3f}, Return={result.net_return:.2%})"
        )
    
    def get_best_variant(self, spec_id: UUID) -> Optional[Tuple[MechanismVariant, CompetitionResult]]:
        """Get the best-performing variant for a mechanism.
        
        Returns None if no variants passed the gate.
        """
        passed = [
            (self._variants[vid], res)
            for vid, res in self._results.items()
            if res.spec_id == spec_id and res.passed_gate
        ]
        
        if not passed:
            return None
        
        # Sort by Sharpe
        passed.sort(key=lambda x: x[1].sharpe, reverse=True)
        return passed[0]
    
    def get_all_results(self, spec_id: UUID) -> List[CompetitionResult]:
        """Get all results for a mechanism."""
        return [
            res for res in self._results.values()
            if res.spec_id == spec_id
        ]
    
    def get_search_summary(self, spec_id: UUID) -> Dict:
        """Get summary of the competition search for a mechanism."""
        results = self.get_all_results(spec_id)
        
        if not results:
            return {'status': 'no_results'}
        
        passed = [r for r in results if r.passed_gate]
        failed = [r for r in results if not r.passed_gate]
        
        sharpes = [r.sharpe for r in results]
        passed_sharpes = [r.sharpe for r in passed]
        
        return {
            'total_variants_tested': len(results),
            'passed': len(passed),
            'failed': len(failed),
            'pass_rate': len(passed) / len(results) if results else 0,
            'best_sharpe': max(sharpes) if sharpes else 0,
            'median_sharpe': sorted(sharpes)[len(sharpes)//2] if sharpes else 0,
            'best_passed_sharpe': max(passed_sharpes) if passed_sharpes else None,
            'grid_dimensions': len(self._grid_definitions.get(spec_id, {}))
        }
