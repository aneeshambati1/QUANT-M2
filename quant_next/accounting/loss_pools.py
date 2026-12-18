"""Loss pool management with character preservation."""

from datetime import date
from decimal import Decimal
from typing import List, Dict, Optional, Set, Tuple
from uuid import UUID, uuid4
from dataclasses import dataclass
import logging

from quant_next.core.enums import HoldingPeriod
from quant_next.accounting.tax_lots import Disposal

logger = logging.getLogger(__name__)

# Loss carry-forward rules (Indian tax law - verify before production use)
LOSS_CARRY_FORWARD_YEARS = 8  # Losses can be carried forward for 8 years
STCL_CAN_OFFSET_STCG = True   # Short-term capital loss can offset short-term gains
STCL_CAN_OFFSET_LTCG = True   # Short-term capital loss can offset long-term gains
LTCL_CAN_OFFSET_LTCG = True   # Long-term capital loss can offset long-term gains
LTCL_CAN_OFFSET_STCG = False  # Long-term capital loss CANNOT offset short-term gains


@dataclass(frozen=True)
class LossPoolEntry:
    """Individual loss pool entry.
    
    Attributes:
        entry_id: Unique identifier
        originating_year: Assessment year when loss originated
        loss_character: SHORT_TERM or LONG_TERM
        original_amount: Original loss amount
        utilized_amount: Amount already utilized
        expiry_year: Year when this loss expires
        filing_eligible: Whether loss return was filed on time
        source_disposal_ids: Disposals that created this loss
    """
    entry_id: UUID
    originating_year: int
    loss_character: HoldingPeriod
    original_amount: Decimal
    utilized_amount: Decimal = Decimal('0')
    expiry_year: int = 0
    filing_eligible: bool = True
    source_disposal_ids: Tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.entry_id, UUID):
            raise TypeError("loss pool entry_id must be a UUID")
        if (
            isinstance(self.originating_year, bool)
            or not isinstance(self.originating_year, int)
            or self.originating_year < 1
        ):
            raise ValueError("originating_year must be a positive integer")
        if (
            isinstance(self.expiry_year, bool)
            or not isinstance(self.expiry_year, int)
            or self.expiry_year < self.originating_year
        ):
            raise ValueError("expiry_year must be an integer no earlier than originating_year")
        if not isinstance(self.loss_character, HoldingPeriod):
            raise TypeError("loss_character must be a HoldingPeriod")
        for name, amount in (
            ("original_amount", self.original_amount),
            ("utilized_amount", self.utilized_amount),
        ):
            if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
                raise ValueError(f"{name} must be a finite non-negative Decimal")
        if self.utilized_amount > self.original_amount:
            raise ValueError("utilized_amount cannot exceed original_amount")
        if not isinstance(self.filing_eligible, bool):
            raise TypeError("filing_eligible must be a boolean")
        if not isinstance(self.source_disposal_ids, tuple):
            raise TypeError("source_disposal_ids must be an immutable tuple")
        if not self.source_disposal_ids or any(
            not isinstance(item, UUID) for item in self.source_disposal_ids
        ):
            raise ValueError("source_disposal_ids must contain disposal UUIDs")
        if len(set(self.source_disposal_ids)) != len(self.source_disposal_ids):
            raise ValueError("source_disposal_ids must be unique")
    
    @property
    def remaining_amount(self) -> Decimal:
        """Remaining unutilized loss amount."""
        return self.original_amount - self.utilized_amount
    
    @property
    def is_expired(self) -> bool:
        """Check if this loss has expired."""
        # Will be checked against current assessment year
        return False  # Placeholder - actual check in LossPoolManager
    
    @property
    def is_exhausted(self) -> bool:
        """Check if this loss is fully utilized."""
        return self.remaining_amount <= Decimal('0')
    
    def can_offset(self, gain_character: HoldingPeriod) -> bool:
        """Check if this loss can offset a gain of given character.
        
        Rules (Indian tax law):
        - STCL can offset both STCG and LTCG
        - LTCL can only offset LTCG
        """
        if self.loss_character == HoldingPeriod.SHORT_TERM:
            return STCL_CAN_OFFSET_STCG or gain_character == HoldingPeriod.LONG_TERM
        else:  # LONG_TERM
            if gain_character == HoldingPeriod.SHORT_TERM:
                return LTCL_CAN_OFFSET_STCG
            return LTCL_CAN_OFFSET_LTCG


class LossPoolManager:
    """Manage loss pools with character preservation and expiry tracking.
    
    Maintains separate pools for short-term and long-term capital losses.
    Enforces set-off rules and expiry timelines per Indian tax law.
    
    Key invariants:
    - Losses retain their original character (STCL/LTCL)
    - Losses expire after 8 assessment years
    - Only timely-filed losses can be carried forward
    - Set-off follows strict character matching rules
    """
    
    def __init__(self):
        self._pools: Dict[UUID, LossPoolEntry] = {}  # entry_id -> LossPoolEntry
        self._by_year: Dict[int, List[UUID]] = {}    # originating_year -> [entry_ids]
        self._by_character: Dict[HoldingPeriod, List[UUID]] = {
            HoldingPeriod.SHORT_TERM: [],
            HoldingPeriod.LONG_TERM: []
        }
    
    def add_loss(self, disposal: Disposal, assessment_year: int,
                filing_eligible: bool = True,
                carry_forward_years: int = LOSS_CARRY_FORWARD_YEARS) -> Optional[UUID]:
        """Add a loss from a disposal to the appropriate pool.
        
        Args:
            disposal: Disposal that generated the loss
            assessment_year: Assessment year (e.g., 2024 for FY 2023-24)
            filing_eligible: Whether loss return was filed on time
            
        Returns:
            Entry ID if loss was added, None if not a loss
        """
        if not isinstance(disposal, Disposal):
            raise TypeError("disposal must be a Disposal")
        if (
            not isinstance(disposal.realized_gain_loss, Decimal)
            or not disposal.realized_gain_loss.is_finite()
        ):
            raise ValueError("disposal realized_gain_loss must be a finite Decimal")
        if (
            isinstance(assessment_year, bool)
            or not isinstance(assessment_year, int)
            or assessment_year < 1
        ):
            raise ValueError("assessment_year must be a positive integer")
        if not isinstance(filing_eligible, bool):
            raise TypeError("filing_eligible must be a boolean")
        if (
            isinstance(carry_forward_years, bool)
            or not isinstance(carry_forward_years, int)
            or carry_forward_years < 0
        ):
            raise ValueError("carry_forward_years must be a non-negative integer")

        # Only add if it's actually a loss.
        if disposal.realized_gain_loss >= 0:
            return None

        if not filing_eligible:
            logger.warning(
                f"Loss from disposal {disposal.disposal_id} not eligible for "
                f"carry-forward (return not filed on time)"
            )
            return None
        
        loss_amount = abs(disposal.realized_gain_loss)
        if any(
            disposal.disposal_id in entry.source_disposal_ids
            for entry in self._pools.values()
        ):
            raise ValueError(
                f"disposal {disposal.disposal_id} has already been registered in a loss pool"
            )
        expiry_year = assessment_year + carry_forward_years

        entry = LossPoolEntry(
            entry_id=uuid4(),
            originating_year=assessment_year,
            loss_character=disposal.holding_period,
            original_amount=loss_amount,
            utilized_amount=Decimal('0'),
            expiry_year=expiry_year,
            filing_eligible=filing_eligible,
            source_disposal_ids=(disposal.disposal_id,)
        )
        
        self._pools[entry.entry_id] = entry
        
        # Index by year
        if assessment_year not in self._by_year:
            self._by_year[assessment_year] = []
        self._by_year[assessment_year].append(entry.entry_id)
        
        # Index by character
        self._by_character[disposal.holding_period].append(entry.entry_id)
        
        logger.info(
            f"Added {disposal.holding_period.value} loss of {loss_amount} "
            f"from AY {assessment_year} (expires AY {expiry_year})"
        )
        
        return entry.entry_id
    
    def utilize_loss(self, gain_amount: Decimal, gain_character: HoldingPeriod,
                    current_assessment_year: int) -> Dict[str, Decimal]:
        """Utilize available losses to offset a gain.
        
        Applies losses in FIFO order (oldest first) following set-off rules.
        
        Args:
            gain_amount: Gain amount to offset
            gain_character: Character of the gain (STCG or LTCG)
            current_assessment_year: Current assessment year
            
        Returns:
            Dictionary with 'utilized_stcl', 'utilized_ltcl', 'remaining_gain'
        """
        if not isinstance(gain_amount, Decimal) or not gain_amount.is_finite() or gain_amount < 0:
            raise ValueError("gain_amount must be a finite non-negative Decimal")
        if not isinstance(gain_character, HoldingPeriod):
            raise TypeError("gain_character must be a HoldingPeriod")
        if (
            isinstance(current_assessment_year, bool)
            or not isinstance(current_assessment_year, int)
            or current_assessment_year < 1
        ):
            raise ValueError("current_assessment_year must be a positive integer")
        if gain_amount == 0:
            return {
                'utilized_stcl': Decimal('0'),
                'utilized_ltcl': Decimal('0'),
                'remaining_gain': Decimal('0')
            }

        remaining_gain = gain_amount
        utilized_stcl = Decimal('0')
        utilized_ltcl = Decimal('0')
        
        # Get eligible entries sorted by originating year (FIFO)
        eligible_entries = self._get_eligible_entries(
            gain_character, current_assessment_year
        )
        
        for entry in eligible_entries:
            if remaining_gain <= 0:
                break
            
            if entry.is_exhausted:
                continue
            
            # Calculate how much we can utilize from this entry
            available = entry.remaining_amount
            utilize_amount = min(available, remaining_gain)
            
            # Update entry (create new immutable entry)
            new_utilized = entry.utilized_amount + utilize_amount
            updated_entry = LossPoolEntry(
                entry_id=entry.entry_id,
                originating_year=entry.originating_year,
                loss_character=entry.loss_character,
                original_amount=entry.original_amount,
                utilized_amount=new_utilized,
                expiry_year=entry.expiry_year,
                filing_eligible=entry.filing_eligible,
                source_disposal_ids=entry.source_disposal_ids
            )
            self._pools[entry.entry_id] = updated_entry
            
            # Track utilization
            if entry.loss_character == HoldingPeriod.SHORT_TERM:
                utilized_stcl += utilize_amount
            else:
                utilized_ltcl += utilize_amount
            
            remaining_gain -= utilize_amount
            
            logger.debug(
                f"Utilized {utilize_amount} from {entry.loss_character.value} loss "
                f"(AY {entry.originating_year})"
            )
        
        return {
            'utilized_stcl': utilized_stcl,
            'utilized_ltcl': utilized_ltcl,
            'remaining_gain': remaining_gain
        }
    
    def _get_eligible_entries(self, gain_character: HoldingPeriod,
                             current_assessment_year: int) -> List[LossPoolEntry]:
        """Get eligible loss entries for offsetting a gain.
        
        Returns entries sorted by originating year (FIFO), excluding
        expired and exhausted entries.
        """
        if not isinstance(gain_character, HoldingPeriod):
            raise TypeError("gain_character must be a HoldingPeriod")
        if (
            isinstance(current_assessment_year, bool)
            or not isinstance(current_assessment_year, int)
            or current_assessment_year < 1
        ):
            raise ValueError("current_assessment_year must be a positive integer")
        eligible = []

        for entry in self._pools.values():
            # Skip exhausted entries
            if entry.is_exhausted:
                continue
            
            # Skip expired entries
            if entry.expiry_year < current_assessment_year:
                continue
            
            # Check if this loss can offset the gain character
            if not entry.can_offset(gain_character):
                continue
            
            eligible.append(entry)
        
        # Sort by originating year (FIFO - oldest first)
        eligible.sort(key=lambda e: e.originating_year)
        
        return eligible
    
    def get_pool_summary(self, current_assessment_year: int) -> Dict[str, Decimal]:
        """Get summary of all loss pools.
        
        Args:
            current_assessment_year: Current assessment year
            
        Returns:
            Dictionary with pool summaries
        """
        if (
            isinstance(current_assessment_year, bool)
            or not isinstance(current_assessment_year, int)
            or current_assessment_year < 1
        ):
            raise ValueError("current_assessment_year must be a positive integer")
        summary = {
            'stcl_original': Decimal('0'),
            'stcl_utilized': Decimal('0'),
            'stcl_remaining': Decimal('0'),
            'ltcl_original': Decimal('0'),
            'ltcl_utilized': Decimal('0'),
            'ltcl_remaining': Decimal('0'),
            'expired_stcl': Decimal('0'),
            'expired_ltcl': Decimal('0')
        }
        
        for entry in self._pools.values():
            is_expired = entry.expiry_year < current_assessment_year
            
            if entry.loss_character == HoldingPeriod.SHORT_TERM:
                summary['stcl_original'] += entry.original_amount
                summary['stcl_utilized'] += entry.utilized_amount
                
                if is_expired:
                    summary['expired_stcl'] += entry.remaining_amount
                else:
                    summary['stcl_remaining'] += entry.remaining_amount
            else:  # LONG_TERM
                summary['ltcl_original'] += entry.original_amount
                summary['ltcl_utilized'] += entry.utilized_amount
                
                if is_expired:
                    summary['expired_ltcl'] += entry.remaining_amount
                else:
                    summary['ltcl_remaining'] += entry.remaining_amount
        
        return summary
    
    def get_entries_by_year(self, assessment_year: int) -> List[LossPoolEntry]:
        """Get all loss pool entries for a specific assessment year.
        
        Args:
            assessment_year: Assessment year
            
        Returns:
            List of entries for that year
        """
        if isinstance(assessment_year, bool) or not isinstance(assessment_year, int) or assessment_year < 1:
            raise ValueError("assessment_year must be a positive integer")
        entry_ids = self._by_year.get(assessment_year, [])
        return [self._pools[eid] for eid in entry_ids]
    
    def validate_integrity(self) -> List[str]:
        """Validate loss pool integrity.
        
        Returns:
            List of validation errors (empty if valid)
        """
        errors = []
        
        for entry in self._pools.values():
            # Check utilized doesn't exceed original
            if entry.utilized_amount > entry.original_amount:
                errors.append(
                    f"Entry {entry.entry_id}: Utilized ({entry.utilized_amount}) "
                    f"exceeds original ({entry.original_amount})"
                )
            
            # Check remaining is non-negative
            if entry.remaining_amount < 0:
                errors.append(
                    f"Entry {entry.entry_id}: Negative remaining amount"
                )
        
        # Verify index consistency
        all_entry_ids = set(self._pools.keys())
        indexed_ids = set()
        
        for year_entries in self._by_year.values():
            indexed_ids.update(year_entries)
        
        for char_entries in self._by_character.values():
            indexed_ids.update(char_entries)
        
        if all_entry_ids != indexed_ids:
            missing = all_entry_ids - indexed_ids
            extra = indexed_ids - all_entry_ids
            if missing:
                errors.append(f"Entries missing from indexes: {missing}")
            if extra:
                errors.append(f"Extra entries in indexes: {extra}")
        
        return errors
