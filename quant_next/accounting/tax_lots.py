"""FIFO tax lot ledger for dematerialized securities.

Stage 2A-1 changes from pre-Stage-2 version:
- Holding period uses calendar-month rule (>12 months), not fixed 365 days.
  Per ITA s.2(42A) and CBDT clarification: acquired on day D of month M
  becomes long-term on day D+1 of month M+12.
- Corporate-action adjustment support (split/bonus) preserving monetary
  cost basis, acquisition date, and historical disposal records exactly.
- days_to_ltcg() method for tax-aware holding decisions.

All existing public methods, signatures, idempotency guards, FIFO validation,
thread-safety behaviour and unrelated functionality are preserved.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional, Dict, Tuple
from uuid import UUID, uuid4
from dataclasses import dataclass, field, replace
import logging
import threading
import calendar

from quant_next.core.enums import TaxLotMethod, HoldingPeriod
from quant_next.core.exceptions import TaxLotError, InsufficientFundsError

logger = logging.getLogger(__name__)


def _add_months(d: date, months: int) -> date:
    """Add calendar months to a date, clamping day to valid range.

    Examples:
        2024-01-15 + 12 months = 2025-01-15
        2024-02-29 + 12 months = 2025-02-28 (clamped)
        2024-01-31 + 1 month  = 2024-02-29 (leap year) or 2024-02-28
    """
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    max_day = calendar.monthrange(year, month)[1]
    day = min(d.day, max_day)
    return date(year, month, day)


def is_long_term_holding(acquisition_date: date, disposal_date: date) -> bool:
    """True if holding period exceeds 12 calendar months.

    Per s.2(42A) and CBDT guidance: acquired on day D of month M,
    becomes long-term on day D+1 of month M+12.
    Example: acquired 15-Jan-2024 → LTCG from 16-Jan-2025 onward.
    Acquired 29-Feb-2024 → 12 months = 28-Feb-2025 → LTCG from 1-Mar-2025.
    """
    ltcg_eligible_from = _add_months(acquisition_date, 12)
    first_ltcg_day = ltcg_eligible_from + timedelta(days=1)
    return disposal_date >= first_ltcg_day


def days_until_ltcg(acquisition_date: date, as_of: date) -> int:
    """Days remaining until lot becomes long-term. Negative if already LT."""
    ltcg_eligible_from = _add_months(acquisition_date, 12)
    first_ltcg_day = ltcg_eligible_from + timedelta(days=1)
    return (first_ltcg_day - as_of).days


@dataclass(frozen=True)
class TaxLot:
    """Immutable tax lot representing a specific acquisition.
    
    Attributes:
        lot_id: Unique identifier for this lot
        security_id: Security identifier
        acquisition_date: Date of acquisition
        acquisition_price: Price per unit at acquisition
        quantity: Original quantity acquired
        remaining_quantity: Quantity still held
        acquisition_costs: Total acquisition costs (brokerage, STT, etc.)
        stt_paid_on_acquisition: Whether STT was paid on acquisition
        fifo_rank: Rank for FIFO ordering (lower = older)
    """
    lot_id: UUID
    security_id: UUID
    acquisition_date: date
    acquisition_price: Decimal
    quantity: Decimal
    remaining_quantity: Decimal
    acquisition_costs: Decimal
    stt_paid_on_acquisition: bool
    fifo_rank: int
    reference_id: Optional[str] = None
    disposed_cost_basis: Decimal = Decimal('0')
    
    @property
    def total_acquisition_cost(self) -> Decimal:
        """Exact (unrounded) total acquisition cost of the original lot."""
        return (self.acquisition_price * self.quantity) + self.acquisition_costs
    
    @property
    def cost_basis_per_unit(self) -> Decimal:
        """Display-only rounded cost basis per unit including acquisition costs.
        
        Not used for disposal accounting (D7): disposals use exact
        proportional cost from ``total_acquisition_cost``.
        """
        if self.quantity == 0:
            return Decimal('0')
        total_cost = (self.acquisition_price * self.quantity) + self.acquisition_costs
        return (total_cost / self.quantity).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    
    @property
    def total_cost_basis(self) -> Decimal:
        """Exact cost basis of remaining quantity.
        
        Invariant (D7): total_acquisition_cost == disposed_cost_basis
        + total_cost_basis, exactly (no per-unit rounding drift).
        """
        return self.total_acquisition_cost - self.disposed_cost_basis
    
    def holding_period_days(self, as_of: date) -> int:
        """Calculate holding period in days."""
        return (as_of - self.acquisition_date).days
    
    def holding_period_classification(self, as_of: date) -> HoldingPeriod:
        """Classify holding period for tax purposes.

        Uses calendar-month rule per ITA s.2(42A): >12 calendar months = LTCG.
        Replaces the previous fixed 365-day approximation.
        """
        if is_long_term_holding(self.acquisition_date, as_of):
            return HoldingPeriod.LONG_TERM
        return HoldingPeriod.SHORT_TERM
    
    def days_to_ltcg(self, as_of: date) -> int:
        """Days remaining until this lot becomes long-term.

        Returns negative values if already long-term.
        """
        return days_until_ltcg(self.acquisition_date, as_of)
    
    def is_fully_disposed(self) -> bool:
        """Check if lot is fully disposed."""
        return self.remaining_quantity <= Decimal('0')


@dataclass(frozen=True)
class Disposal:
    """Record of a disposal from a tax lot.
    
    Attributes:
        disposal_id: Unique identifier
        lot_id: Source tax lot
        disposal_date: Date of disposal
        quantity: Quantity disposed
        proceeds_per_unit: Sale price per unit
        disposal_costs: Total disposal costs
        realized_gain_loss: Net realized gain or loss
        holding_period: Short-term or long-term
    """
    disposal_id: UUID
    lot_id: UUID
    disposal_date: date
    quantity: Decimal
    proceeds_per_unit: Decimal
    disposal_costs: Decimal
    realized_gain_loss: Decimal
    holding_period: HoldingPeriod
    reference_id: Optional[str] = None
    
    @property
    def total_proceeds(self) -> Decimal:
        """Total proceeds from disposal."""
        return self.proceeds_per_unit * self.quantity
    
    @property
    def cost_basis(self) -> Decimal:
        """Cost basis of disposed quantity."""
        return self.total_proceeds - self.realized_gain_loss - self.disposal_costs


class TaxLotLedger:
    """FIFO tax lot ledger for dematerialized securities.
    
    Maintains complete history of all acquisitions and disposals.
    Enforces FIFO ordering as required by Indian tax law for demat securities.
    
    Key invariants:
    - Lots are never deleted, only marked as fully disposed
    - FIFO ordering is strictly enforced
    - All disposals create immutable Disposal records
    - Cost basis includes all acquisition costs
    """
    
    def __init__(self, lot_method: TaxLotMethod = TaxLotMethod.FIFO):
        if lot_method != TaxLotMethod.FIFO:
            raise TaxLotError("Only FIFO method is currently supported for Indian demat securities")
        
        self.lot_method = lot_method
        self._lock = threading.RLock()
        self._acq_refs: Dict[str, Tuple[Tuple, UUID]] = {}
        self._disp_refs: Dict[str, Tuple[Tuple, List[UUID]]] = {}
        self._lots: Dict[UUID, TaxLot] = {}  # lot_id -> TaxLot
        self._disposals: List[Disposal] = []
        self._fifo_counters: Dict[UUID, int] = {}  # security_id -> next rank
        self._acquisition_history: List[TaxLot] = []  # Chronological record
    
    def acquire(self, security_id: UUID, acquisition_date: date,
                price: Decimal, quantity: Decimal,
                acquisition_costs: Decimal = Decimal('0'),
                stt_paid: bool = True,
                reference_id: Optional[str] = None) -> TaxLot:
        """Record acquisition of securities.
        
        Args:
            security_id: Security identifier
            acquisition_date: Date of acquisition
            price: Price per unit
            quantity: Quantity acquired
            acquisition_costs: Total acquisition costs (brokerage, STT, stamp duty, etc.)
            stt_paid: Whether STT was paid on acquisition (required for LTCG eligibility)
            
        Returns:
            Created TaxLot
            
        Raises:
            TaxLotError: If parameters are invalid
        """
        if quantity <= 0:
            raise TaxLotError(f"Quantity must be positive, got {quantity}")
        if price < 0:
            raise TaxLotError(f"Price cannot be negative, got {price}")
        if acquisition_costs < 0:
            raise TaxLotError(f"Acquisition costs cannot be negative, got {acquisition_costs}")
        
        payload = (security_id, acquisition_date, price, quantity,
                   acquisition_costs, stt_paid)
        with self._lock:
            if reference_id is not None and reference_id in self._acq_refs:
                prev_payload, lot_id = self._acq_refs[reference_id]
                if prev_payload != payload:
                    raise TaxLotError(
                        f"Reference {reference_id!r} already recorded with a "
                        f"different payload (accounting integrity violation)"
                    )
                return self._lots[lot_id]
            
            if security_id not in self._fifo_counters:
                self._fifo_counters[security_id] = 0
            self._fifo_counters[security_id] += 1
            
            lot = TaxLot(
                lot_id=uuid4(),
                security_id=security_id,
                acquisition_date=acquisition_date,
                acquisition_price=price,
                quantity=quantity,
                remaining_quantity=quantity,
                acquisition_costs=acquisition_costs,
                stt_paid_on_acquisition=stt_paid,
                fifo_rank=self._fifo_counters[security_id],
                reference_id=reference_id
            )
            
            self._lots[lot.lot_id] = lot
            self._acquisition_history.append(lot)
            if reference_id is not None:
                self._acq_refs[reference_id] = (payload, lot.lot_id)
        
        logger.info(
            f"Acquired {quantity} units of {security_id} at {price} "
            f"(lot {lot.lot_id}, rank {lot.fifo_rank})"
        )
        
        return lot
    
    def dispose(self, security_id: UUID, disposal_date: date,
                quantity: Decimal, proceeds_per_unit: Decimal,
                disposal_costs: Decimal = Decimal('0'),
                reference_id: Optional[str] = None) -> List[Disposal]:
        """Dispose of securities following FIFO ordering.
        
        Args:
            security_id: Security identifier
            disposal_date: Date of disposal
            quantity: Quantity to dispose
            proceeds_per_unit: Sale price per unit
            disposal_costs: Total disposal costs
            
        Returns:
            List of Disposal records (may span multiple lots)
            
        Raises:
            InsufficientFundsError: If insufficient quantity available
            TaxLotError: If parameters are invalid
        """
        if quantity <= 0:
            raise TaxLotError(f"Disposal quantity must be positive, got {quantity}")
        if proceeds_per_unit < 0:
            raise TaxLotError(f"Proceeds cannot be negative, got {proceeds_per_unit}")
        
        payload = (security_id, disposal_date, quantity,
                   proceeds_per_unit, disposal_costs)
        with self._lock:
            if reference_id is not None and reference_id in self._disp_refs:
                prev_payload, disp_ids = self._disp_refs[reference_id]
                if prev_payload != payload:
                    raise TaxLotError(
                        f"Reference {reference_id!r} already recorded with a "
                        f"different payload (accounting integrity violation)"
                    )
                by_id = {d.disposal_id: d for d in self._disposals}
                return [by_id[i] for i in disp_ids]
            
            available_lots = [
                lot for lot in self._lots.values()
                if lot.security_id == security_id and lot.remaining_quantity > 0
            ]
            if not available_lots:
                raise InsufficientFundsError(
                    f"No available lots for security {security_id}"
                )
            available_lots.sort(key=lambda l: l.fifo_rank)
            total_available = sum(lot.remaining_quantity for lot in available_lots)
            if total_available < quantity:
                raise InsufficientFundsError(
                    f"Insufficient quantity for {security_id}: "
                    f"requested {quantity}, available {total_available}"
                )
            
            plans = []
            remaining_to_dispose = quantity
            used_lots = []
            for lot in available_lots:
                if remaining_to_dispose <= 0:
                    break
                used_lots.append(lot)
                remaining_to_dispose -= min(remaining_to_dispose, lot.remaining_quantity)
            
            allocated_costs = Decimal('0')
            planned_qty = Decimal('0')
            for idx, lot in enumerate(used_lots):
                dispose_from_lot = min(quantity - planned_qty, lot.remaining_quantity)
                planned_qty += dispose_from_lot
                last = (idx == len(used_lots) - 1)
                
                if last:
                    lot_disposal_costs = disposal_costs - allocated_costs
                else:
                    lot_disposal_costs = (
                        disposal_costs * dispose_from_lot / quantity
                    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    allocated_costs += lot_disposal_costs
                
                exact_unit_cost = lot.total_acquisition_cost / lot.quantity
                if dispose_from_lot == lot.remaining_quantity:
                    cost_basis = lot.total_cost_basis
                else:
                    cost_basis = (exact_unit_cost * dispose_from_lot).quantize(
                        Decimal('0.01'), rounding=ROUND_HALF_UP)
                
                proceeds = proceeds_per_unit * dispose_from_lot
                realized = proceeds - cost_basis - lot_disposal_costs
                plans.append((lot, dispose_from_lot, lot_disposal_costs,
                              cost_basis, realized))
            
            disposals = []
            for lot, dispose_from_lot, lot_disposal_costs, cost_basis, realized in plans:
                holding_period = lot.holding_period_classification(disposal_date)
                disposal = Disposal(
                    disposal_id=uuid4(),
                    lot_id=lot.lot_id,
                    disposal_date=disposal_date,
                    quantity=dispose_from_lot,
                    proceeds_per_unit=proceeds_per_unit,
                    disposal_costs=lot_disposal_costs,
                    realized_gain_loss=realized,
                    holding_period=holding_period,
                    reference_id=reference_id
                )
                disposals.append(disposal)
                self._disposals.append(disposal)
                
                updated_lot = replace(
                    lot,
                    remaining_quantity=lot.remaining_quantity - dispose_from_lot,
                    disposed_cost_basis=lot.disposed_cost_basis + cost_basis
                )
                self._lots[lot.lot_id] = updated_lot
                
                logger.debug(
                    f"Disposed {dispose_from_lot} from lot {lot.lot_id} "
                    f"(remaining: {updated_lot.remaining_quantity})"
                )
            
            if reference_id is not None:
                self._disp_refs[reference_id] = (
                    payload, [d.disposal_id for d in disposals]
                )
            
            logger.info(
                f"Disposed {quantity} units of {security_id} across {len(disposals)} lots"
            )
            
            return disposals
    
    def adjust_for_corporate_action(self, security_id: UUID,
                                     ratio_numerator: int,
                                     ratio_denominator: int) -> int:
        """Adjust all lots for a split or bonus issue.

        Preserves:
        - acquisition_date (unchanged)
        - acquisition_costs (monetary amount, unchanged)
        - disposed_cost_basis (monetary amount, unchanged)
        - All historical Disposal records (immutable, unchanged)
        - The invariant: total_acquisition_cost == disposed_cost_basis + total_cost_basis

        Changes:
        - quantity *= (numerator / denominator)
        - remaining_quantity *= (numerator / denominator)
        - acquisition_price /= (numerator / denominator)

        Fractional entitlements are preserved exactly (no rounding).
        Returns the number of lots adjusted.
        """
        if ratio_denominator <= 0:
            raise TaxLotError("Corporate action ratio denominator must be positive")
        if ratio_numerator <= 0:
            raise TaxLotError("Corporate action ratio numerator must be positive")

        multiplier = Decimal(ratio_numerator) / Decimal(ratio_denominator)

        with self._lock:
            adjusted = 0
            for lot_id, lot in self._lots.items():
                if lot.security_id != security_id:
                    continue
                new_qty = lot.quantity * multiplier
                new_remaining = lot.remaining_quantity * multiplier
                new_price = lot.acquisition_price / multiplier
                updated = replace(
                    lot,
                    quantity=new_qty,
                    remaining_quantity=new_remaining,
                    acquisition_price=new_price,
                )
                # Verify monetary invariant is preserved
                assert updated.total_acquisition_cost == lot.total_acquisition_cost, \
                    f"CA adjustment broke cost invariant for lot {lot_id}"
                assert updated.disposed_cost_basis == lot.disposed_cost_basis, \
                    f"CA adjustment changed disposed_cost_basis for lot {lot_id}"
                self._lots[lot_id] = updated
                adjusted += 1

            logger.info(
                f"CA adjustment {ratio_numerator}:{ratio_denominator} for {security_id}: "
                f"{adjusted} lots adjusted"
            )
            return adjusted
    
    def has_acquisition_reference(self, reference_id: str) -> bool:
        """Whether an acquisition was recorded under this reference."""
        with self._lock:
            return reference_id in self._acq_refs
    
    def has_disposal_reference(self, reference_id: str) -> bool:
        """Whether a disposal was recorded under this reference."""
        with self._lock:
            return reference_id in self._disp_refs
    
    def get_disposals_by_reference(self, reference_id: str) -> List[Disposal]:
        """Disposals recorded under a reference (empty if none)."""
        with self._lock:
            entry = self._disp_refs.get(reference_id)
            if entry is None:
                return []
            ids = set(entry[1])
            return [d for d in self._disposals if d.disposal_id in ids]
    
    def get_lot_by_reference(self, reference_id: str) -> Optional[TaxLot]:
        """Lot recorded under an acquisition reference (None if none)."""
        with self._lock:
            entry = self._acq_refs.get(reference_id)
            return self._lots.get(entry[1]) if entry else None
    
    def get_lots_for_security(self, security_id: UUID,
                             include_disposed: bool = False) -> List[TaxLot]:
        """Get all tax lots for a security.
        
        Args:
            security_id: Security identifier
            include_disposed: Whether to include fully disposed lots
            
        Returns:
            List of tax lots sorted by FIFO rank
        """
        lots = [
            lot for lot in self._lots.values()
            if lot.security_id == security_id
        ]
        
        if not include_disposed:
            lots = [lot for lot in lots if not lot.is_fully_disposed()]
        
        lots.sort(key=lambda l: l.fifo_rank)
        return lots
    
    def get_total_position(self, security_id: UUID) -> Decimal:
        """Get total remaining position for a security.
        
        Args:
            security_id: Security identifier
            
        Returns:
            Total remaining quantity
        """
        lots = self.get_lots_for_security(security_id, include_disposed=False)
        return sum(lot.remaining_quantity for lot in lots)
    
    def get_cost_basis(self, security_id: UUID) -> Decimal:
        """Get total cost basis for remaining position.
        
        Args:
            security_id: Security identifier
            
        Returns:
            Total cost basis
        """
        lots = self.get_lots_for_security(security_id, include_disposed=False)
        return sum(lot.total_cost_basis for lot in lots)
    
    def get_average_cost(self, security_id: UUID) -> Optional[Decimal]:
        """Get average cost per unit for remaining position.
        
        Args:
            security_id: Security identifier
            
        Returns:
            Average cost per unit, or None if no position
        """
        total_qty = self.get_total_position(security_id)
        if total_qty == 0:
            return None
        
        total_cost = self.get_cost_basis(security_id)
        return (total_cost / total_qty).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    
    def get_disposals_for_security(self, security_id: UUID) -> List[Disposal]:
        """Get all disposals for a security.
        
        Args:
            security_id: Security identifier
            
        Returns:
            List of disposals in chronological order
        """
        lot_ids = {
            lot.lot_id for lot in self._lots.values()
            if lot.security_id == security_id
        }
        
        disposals = [d for d in self._disposals if d.lot_id in lot_ids]
        disposals.sort(key=lambda d: d.disposal_date)
        return disposals
    
    def get_realized_gains_losses(self, security_id: Optional[UUID] = None,
                                 start_date: Optional[date] = None,
                                 end_date: Optional[date] = None) -> Dict[str, Decimal]:
        """Get realized gains/losses broken down by holding period.
        
        Args:
            security_id: Optional security filter
            start_date: Optional start date filter
            end_date: Optional end date filter
            
        Returns:
            Dictionary with 'short_term_gain', 'short_term_loss', 
            'long_term_gain', 'long_term_loss' keys
        """
        result = {
            'short_term_gain': Decimal('0'),
            'short_term_loss': Decimal('0'),
            'long_term_gain': Decimal('0'),
            'long_term_loss': Decimal('0')
        }
        
        for disposal in self._disposals:
            # Apply filters
            if security_id:
                lot = self._lots.get(disposal.lot_id)
                if not lot or lot.security_id != security_id:
                    continue
            
            if start_date and disposal.disposal_date < start_date:
                continue
            if end_date and disposal.disposal_date > end_date:
                continue
            
            # Categorize gain/loss
            if disposal.holding_period == HoldingPeriod.SHORT_TERM:
                if disposal.realized_gain_loss >= 0:
                    result['short_term_gain'] += disposal.realized_gain_loss
                else:
                    result['short_term_loss'] += abs(disposal.realized_gain_loss)
            else:  # LONG_TERM
                if disposal.realized_gain_loss >= 0:
                    result['long_term_gain'] += disposal.realized_gain_loss
                else:
                    result['long_term_loss'] += abs(disposal.realized_gain_loss)
        
        return result
    
    def validate_fifo_integrity(self) -> List[str]:
        """Validate FIFO ordering integrity.
        
        Returns:
            List of validation errors (empty if valid)
        """
        errors = []
        
        # Group lots by security
        lots_by_security: Dict[UUID, List[TaxLot]] = {}
        for lot in self._lots.values():
            if lot.security_id not in lots_by_security:
                lots_by_security[lot.security_id] = []
            lots_by_security[lot.security_id].append(lot)
        
        # Check FIFO ordering within each security
        for security_id, lots in lots_by_security.items():
            # Sort by acquisition date, then by rank
            sorted_lots = sorted(lots, key=lambda l: (l.acquisition_date, l.fifo_rank))
            
            # Verify ranks are sequential
            expected_rank = 1
            for lot in sorted_lots:
                if lot.fifo_rank != expected_rank:
                    errors.append(
                        f"Security {security_id}: Expected rank {expected_rank}, "
                        f"got {lot.fifo_rank} for lot {lot.lot_id}"
                    )
                expected_rank += 1
        
        # Verify disposal quantities don't exceed acquisitions
        for lot in self._lots.values():
            disposed_qty = sum(
                d.quantity for d in self._disposals if d.lot_id == lot.lot_id
            )
            expected_remaining = lot.quantity - disposed_qty
            
            if abs(lot.remaining_quantity - expected_remaining) > Decimal('0.0001'):
                errors.append(
                    f"Lot {lot.lot_id}: Remaining quantity mismatch. "
                    f"Expected {expected_remaining}, got {lot.remaining_quantity}"
                )
        
        return errors
