"""FIFO tax lot ledger for dematerialized securities.

Stage 2A-1 (revised):
- Holding period uses calendar-month rule per ITD guidance: holding is
  counted from acquisition date through the day immediately preceding
  transfer. Acquisition on day D becomes LTCG on day D+12months+2.
- Split adjustments are idempotent via action_id deduplication.
- Bonus shares create separate lots with allotment-date holding periods.
- Historical Disposal records remain immutable in pre-adjustment units.
- Monetary cost-basis invariants preserved through all adjustments.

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
    """Add calendar months to a date, clamping day to valid range."""
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    max_day = calendar.monthrange(year, month)[1]
    day = min(d.day, max_day)
    return date(year, month, day)


def is_long_term_holding(acquisition_date: date, disposal_date: date) -> bool:
    """True if holding period exceeds 12 calendar months per ITD rules.

    Holding is counted from acquisition date through the day immediately
    preceding the transfer date. A transfer on day T means holding covers
    acquisition_date through T-1 inclusive.

    For LTCG, the holding must exceed 12 calendar months, meaning:
      disposal_date > _add_months(acquisition_date, 12) + 1 day
    i.e., the first LTCG transfer date is _add_months(acq, 12) + 2 days.

    Examples:
        Acquired 15-Jan-2024:
          Transfer 16-Jan-2025 → holding 15-Jan-24..15-Jan-25 = 12mo → STCG
          Transfer 17-Jan-2025 → holding 15-Jan-24..16-Jan-25 = 12mo+1d → LTCG
        Acquired 29-Feb-2024:
          Transfer 1-Mar-2025  → holding 29-Feb-24..28-Feb-25 = 12mo → STCG
          Transfer 2-Mar-2025  → holding 29-Feb-24..1-Mar-25  = 12mo+1d → LTCG
        Acquired 31-Jan-2024:
          Transfer 1-Feb-2025  → holding 31-Jan-24..31-Jan-25 = 12mo → STCG
          Transfer 2-Feb-2025  → holding 31-Jan-24..1-Feb-25  = 12mo+1d → LTCG
    """
    twelve_months_anniversary = _add_months(acquisition_date, 12)
    # Day after anniversary is still within 12 months (holding through that day).
    # The day AFTER that is the first day exceeding 12 months.
    first_ltcg_transfer_date = twelve_months_anniversary + timedelta(days=2)
    return disposal_date >= first_ltcg_transfer_date


def days_until_ltcg(acquisition_date: date, as_of: date) -> int:
    """Days until a transfer on as_of would qualify as LTCG.

    Returns 0 if a transfer today qualifies as LTCG.
    Returns positive N if N more days of holding are needed.
    Returns negative if already well past the boundary.

    Note: this answers "if I transferred today, would it be LTCG?"
    using the same boundary as is_long_term_holding.
    """
    twelve_months_anniversary = _add_months(acquisition_date, 12)
    first_ltcg_transfer_date = twelve_months_anniversary + timedelta(days=2)
    return (first_ltcg_transfer_date - as_of).days


@dataclass(frozen=True)
class TaxLot:
    """Immutable tax lot representing a specific acquisition.

    Attributes:
        lot_id: Unique identifier for this lot
        security_id: Security identifier
        acquisition_date: Date of acquisition (or allotment for bonus shares)
        acquisition_price: Price per unit at acquisition (0 for bonus shares)
        quantity: Current quantity (adjusted for splits; original for bonus)
        remaining_quantity: Quantity still held (adjusted for splits)
        acquisition_costs: Total acquisition costs (monetary, unchanged by splits)
        stt_paid_on_acquisition: Whether STT was paid
        fifo_rank: Rank for FIFO ordering (lower = older)
        reference_id: External reference for idempotent acquisition
        disposed_cost_basis: Monetary cost allocated to historical disposals
        split_factor: Cumulative split multiplier (Decimal("1") if no splits)
        is_bonus: True if this lot represents bonus shares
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
    split_factor: Decimal = Decimal('1')
    is_bonus: bool = False

    @property
    def total_acquisition_cost(self) -> Decimal:
        """Exact total acquisition cost. Unchanged by splits."""
        return (self.acquisition_price * self.quantity) + self.acquisition_costs

    @property
    def cost_basis_per_unit(self) -> Decimal:
        """Display-only rounded cost basis per unit."""
        if self.quantity == 0:
            return Decimal('0')
        total_cost = (self.acquisition_price * self.quantity) + self.acquisition_costs
        return (total_cost / self.quantity).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    @property
    def total_cost_basis(self) -> Decimal:
        """Exact monetary cost basis of remaining shares.

        Invariant: total_acquisition_cost == disposed_cost_basis + total_cost_basis
        """
        return self.total_acquisition_cost - self.disposed_cost_basis

    @property
    def original_quantity(self) -> Decimal:
        """Original acquisition quantity before any split adjustments."""
        if self.split_factor == Decimal('1'):
            return self.quantity
        return self.quantity / self.split_factor

    def holding_period_days(self, as_of: date) -> int:
        return (as_of - self.acquisition_date).days

    def holding_period_classification(self, as_of: date) -> HoldingPeriod:
        """Classify using calendar-month rule per ITD guidance."""
        if is_long_term_holding(self.acquisition_date, as_of):
            return HoldingPeriod.LONG_TERM
        return HoldingPeriod.SHORT_TERM

    def days_to_ltcg(self, as_of: date) -> int:
        """Days until a transfer on as_of would qualify as LTCG."""
        return days_until_ltcg(self.acquisition_date, as_of)

    def is_fully_disposed(self) -> bool:
        return self.remaining_quantity <= Decimal('0')


@dataclass(frozen=True)
class Disposal:
    """Record of a disposal from a tax lot. Immutable once created."""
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
        return self.proceeds_per_unit * self.quantity

    @property
    def cost_basis(self) -> Decimal:
        return self.total_proceeds - self.realized_gain_loss - self.disposal_costs


class TaxLotLedger:
    """FIFO tax lot ledger for dematerialized securities.

    Key invariants:
    - Lots are never deleted, only marked as fully disposed
    - FIFO ordering is strictly enforced
    - All disposals create immutable Disposal records
    - Cost basis includes all acquisition costs
    - Monetary amounts (acquisition_costs, disposed_cost_basis) are never
      changed by corporate-action adjustments
    - Historical Disposal records preserve pre-adjustment share units
    """

    def __init__(self, lot_method: TaxLotMethod = TaxLotMethod.FIFO):
        if lot_method != TaxLotMethod.FIFO:
            raise TaxLotError("Only FIFO method is currently supported for Indian demat securities")

        self.lot_method = lot_method
        self._lock = threading.RLock()
        self._acq_refs: Dict[str, Tuple[Tuple, UUID]] = {}
        self._disp_refs: Dict[str, Tuple[Tuple, List[UUID]]] = {}
        self._applied_ca_actions: Dict[str, Tuple[Tuple, int]] = {}
        self._lots: Dict[UUID, TaxLot] = {}
        self._disposals: List[Disposal] = []
        self._fifo_counters: Dict[UUID, int] = {}
        self._acquisition_history: List[TaxLot] = []

    def acquire(self, security_id: UUID, acquisition_date: date,
                price: Decimal, quantity: Decimal,
                acquisition_costs: Decimal = Decimal('0'),
                stt_paid: bool = True,
                reference_id: Optional[str] = None) -> TaxLot:
        """Record acquisition of securities."""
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
                        f"different payload (accounting integrity violation)")
                return self._lots[lot_id]

            if security_id not in self._fifo_counters:
                self._fifo_counters[security_id] = 0
            self._fifo_counters[security_id] += 1

            lot = TaxLot(
                lot_id=uuid4(), security_id=security_id,
                acquisition_date=acquisition_date, acquisition_price=price,
                quantity=quantity, remaining_quantity=quantity,
                acquisition_costs=acquisition_costs,
                stt_paid_on_acquisition=stt_paid,
                fifo_rank=self._fifo_counters[security_id],
                reference_id=reference_id)

            self._lots[lot.lot_id] = lot
            self._acquisition_history.append(lot)
            if reference_id is not None:
                self._acq_refs[reference_id] = (payload, lot.lot_id)

        logger.info(f"Acquired {quantity} units of {security_id} at {price} "
                     f"(lot {lot.lot_id}, rank {lot.fifo_rank})")
        return lot

    def create_bonus_lots(self, security_id: UUID, allotment_date: date,
                           bonus_ratio_numerator: int, bonus_ratio_denominator: int,
                           source_lot_ids: Optional[List[UUID]] = None,
                           face_value: Decimal = Decimal('0'),
                           reference_id: Optional[str] = None) -> List[TaxLot]:
        """Create separate tax lots for bonus shares.

        Bonus shares have their own holding period starting from allotment_date.
        Cost = face_value (typically ₹0 for fully-paid bonus issues).
        Each source lot generates a proportional bonus lot.

        Args:
            security_id: Security identifier
            allotment_date: Date of bonus allotment (holding period starts here)
            bonus_ratio_numerator: Bonus shares received per denominator shares held
            bonus_ratio_denominator: Shares held per bonus entitlement
            source_lot_ids: Specific lots to compute bonus from (None = all active)
            face_value: Per-share face value (cost basis for bonus shares)
            reference_id: Idempotency reference

        Returns:
            List of newly created bonus TaxLots
        """
        if bonus_ratio_denominator <= 0 or bonus_ratio_numerator <= 0:
            raise TaxLotError("Bonus ratio numerator and denominator must be positive")

        multiplier = Decimal(bonus_ratio_numerator) / Decimal(bonus_ratio_denominator)

        with self._lock:
            if reference_id is not None and reference_id in self._acq_refs:
                raise TaxLotError(
                    f"Bonus reference {reference_id!r} already used")

            if source_lot_ids is not None:
                source_lots = [self._lots[lid] for lid in source_lot_ids
                                if lid in self._lots and not self._lots[lid].is_fully_disposed()]
            else:
                source_lots = [l for l in self._lots.values()
                               if l.security_id == security_id and not l.is_fully_disposed()]

            bonus_lots: List[TaxLot] = []
            for src in sorted(source_lots, key=lambda l: l.fifo_rank):
                bonus_qty = src.remaining_quantity * multiplier
                if bonus_qty <= 0:
                    continue

                if security_id not in self._fifo_counters:
                    self._fifo_counters[security_id] = 0
                self._fifo_counters[security_id] += 1

                bonus_lot = TaxLot(
                    lot_id=uuid4(), security_id=security_id,
                    acquisition_date=allotment_date,
                    acquisition_price=face_value,
                    quantity=bonus_qty, remaining_quantity=bonus_qty,
                    acquisition_costs=Decimal('0'),
                    stt_paid_on_acquisition=False,
                    fifo_rank=self._fifo_counters[security_id],
                    reference_id=f"{reference_id}_bonus_{src.lot_id}" if reference_id else None,
                    is_bonus=True)

                self._lots[bonus_lot.lot_id] = bonus_lot
                self._acquisition_history.append(bonus_lot)
                bonus_lots.append(bonus_lot)

            if reference_id is not None and bonus_lots:
                payload = (security_id, allotment_date, bonus_ratio_numerator,
                           bonus_ratio_denominator, face_value)
                self._acq_refs[reference_id] = (payload, bonus_lots[0].lot_id)

        logger.info(f"Created {len(bonus_lots)} bonus lots for {security_id} "
                     f"({bonus_ratio_numerator}:{bonus_ratio_denominator})")
        return bonus_lots

    def dispose(self, security_id: UUID, disposal_date: date,
                quantity: Decimal, proceeds_per_unit: Decimal,
                disposal_costs: Decimal = Decimal('0'),
                reference_id: Optional[str] = None) -> List[Disposal]:
        """Dispose of securities following FIFO ordering."""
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
                        f"different payload (accounting integrity violation)")
                by_id = {d.disposal_id: d for d in self._disposals}
                return [by_id[i] for i in disp_ids]

            available_lots = [
                lot for lot in self._lots.values()
                if lot.security_id == security_id and lot.remaining_quantity > 0
            ]
            if not available_lots:
                raise InsufficientFundsError(f"No available lots for security {security_id}")
            available_lots.sort(key=lambda l: l.fifo_rank)
            total_available = sum(lot.remaining_quantity for lot in available_lots)
            if total_available < quantity:
                raise InsufficientFundsError(
                    f"Insufficient quantity for {security_id}: "
                    f"requested {quantity}, available {total_available}")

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
                    disposal_id=uuid4(), lot_id=lot.lot_id,
                    disposal_date=disposal_date, quantity=dispose_from_lot,
                    proceeds_per_unit=proceeds_per_unit,
                    disposal_costs=lot_disposal_costs,
                    realized_gain_loss=realized,
                    holding_period=holding_period,
                    reference_id=reference_id)
                disposals.append(disposal)
                self._disposals.append(disposal)

                updated_lot = replace(
                    lot,
                    remaining_quantity=lot.remaining_quantity - dispose_from_lot,
                    disposed_cost_basis=lot.disposed_cost_basis + cost_basis)
                self._lots[lot.lot_id] = updated_lot

            if reference_id is not None:
                self._disp_refs[reference_id] = (
                    payload, [d.disposal_id for d in disposals])

            logger.info(f"Disposed {quantity} units of {security_id} across {len(disposals)} lots")
            return disposals

    def adjust_for_split(self, security_id: UUID,
                          ratio_numerator: int, ratio_denominator: int,
                          action_id: Optional[str] = None) -> int:
        """Adjust all lots for a stock split.

        Idempotent when action_id is provided: same action_id + same ratio
        returns cached result without re-applying. Same action_id + different
        ratio raises TaxLotError.

        Preserves monetary amounts (acquisition_costs, disposed_cost_basis).
        Historical Disposal records remain unchanged in pre-split units.
        Bonus shares (is_bonus=True) are NOT adjusted by splits.

        Returns number of lots adjusted.
        """
        if ratio_denominator <= 0 or ratio_numerator <= 0:
            raise TaxLotError("Split ratio numerator and denominator must be positive")

        payload = (security_id, ratio_numerator, ratio_denominator)

        with self._lock:
            if action_id is not None and action_id in self._applied_ca_actions:
                prev_payload, prev_count = self._applied_ca_actions[action_id]
                if prev_payload == payload:
                    logger.info(f"Split {action_id} already applied ({prev_count} lots), skipping")
                    return prev_count
                raise TaxLotError(
                    f"Action {action_id!r} already applied with ratio "
                    f"{prev_payload[1]}:{prev_payload[2]}, cannot reapply as "
                    f"{ratio_numerator}:{ratio_denominator}")

            multiplier = Decimal(ratio_numerator) / Decimal(ratio_denominator)
            adjusted = 0

            for lot_id, lot in self._lots.items():
                if lot.security_id != security_id:
                    continue
                if lot.is_bonus:
                    continue  # Bonus lots are not split-adjusted

                new_qty = lot.quantity * multiplier
                new_remaining = lot.remaining_quantity * multiplier
                new_price = lot.acquisition_price / multiplier
                new_split_factor = lot.split_factor * multiplier

                updated = replace(
                    lot, quantity=new_qty, remaining_quantity=new_remaining,
                    acquisition_price=new_price, split_factor=new_split_factor)

                assert updated.total_acquisition_cost == lot.total_acquisition_cost, \
                    f"Split broke cost invariant for lot {lot_id}"
                assert updated.disposed_cost_basis == lot.disposed_cost_basis, \
                    f"Split changed disposed_cost_basis for lot {lot_id}"

                self._lots[lot_id] = updated
                adjusted += 1

            if action_id is not None:
                self._applied_ca_actions[action_id] = (payload, adjusted)

            logger.info(f"Split {ratio_numerator}:{ratio_denominator} for {security_id}: "
                         f"{adjusted} lots adjusted (action_id={action_id})")
            return adjusted

    def has_acquisition_reference(self, reference_id: str) -> bool:
        with self._lock:
            return reference_id in self._acq_refs

    def has_disposal_reference(self, reference_id: str) -> bool:
        with self._lock:
            return reference_id in self._disp_refs

    def get_disposals_by_reference(self, reference_id: str) -> List[Disposal]:
        with self._lock:
            entry = self._disp_refs.get(reference_id)
            if entry is None:
                return []
            ids = set(entry[1])
            return [d for d in self._disposals if d.disposal_id in ids]

    def get_lot_by_reference(self, reference_id: str) -> Optional[TaxLot]:
        with self._lock:
            entry = self._acq_refs.get(reference_id)
            return self._lots.get(entry[1]) if entry else None

    def get_lots_for_security(self, security_id: UUID,
                              include_disposed: bool = False) -> List[TaxLot]:
        lots = [lot for lot in self._lots.values() if lot.security_id == security_id]
        if not include_disposed:
            lots = [lot for lot in lots if not lot.is_fully_disposed()]
        lots.sort(key=lambda l: l.fifo_rank)
        return lots

    def get_total_position(self, security_id: UUID) -> Decimal:
        lots = self.get_lots_for_security(security_id, include_disposed=False)
        return sum(lot.remaining_quantity for lot in lots)

    def get_cost_basis(self, security_id: UUID) -> Decimal:
        lots = self.get_lots_for_security(security_id, include_disposed=False)
        return sum(lot.total_cost_basis for lot in lots)

    def get_average_cost(self, security_id: UUID) -> Optional[Decimal]:
        total_qty = self.get_total_position(security_id)
        if total_qty == 0:
            return None
        total_cost = self.get_cost_basis(security_id)
        return (total_cost / total_qty).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    def get_disposals_for_security(self, security_id: UUID) -> List[Disposal]:
        lot_ids = {lot.lot_id for lot in self._lots.values() if lot.security_id == security_id}
        disposals = [d for d in self._disposals if d.lot_id in lot_ids]
        disposals.sort(key=lambda d: d.disposal_date)
        return disposals

    def get_realized_gains_losses(self, security_id: Optional[UUID] = None,
                                  start_date: Optional[date] = None,
                                  end_date: Optional[date] = None) -> Dict[str, Decimal]:
        result = {'short_term_gain': Decimal('0'), 'short_term_loss': Decimal('0'),
                  'long_term_gain': Decimal('0'), 'long_term_loss': Decimal('0')}
        for disposal in self._disposals:
            if security_id:
                lot = self._lots.get(disposal.lot_id)
                if not lot or lot.security_id != security_id:
                    continue
            if start_date and disposal.disposal_date < start_date:
                continue
            if end_date and disposal.disposal_date > end_date:
                continue
            if disposal.holding_period == HoldingPeriod.SHORT_TERM:
                if disposal.realized_gain_loss >= 0:
                    result['short_term_gain'] += disposal.realized_gain_loss
                else:
                    result['short_term_loss'] += abs(disposal.realized_gain_loss)
            else:
                if disposal.realized_gain_loss >= 0:
                    result['long_term_gain'] += disposal.realized_gain_loss
                else:
                    result['long_term_loss'] += abs(disposal.realized_gain_loss)
        return result

    def validate_fifo_integrity(self) -> List[str]:
        errors = []
        lots_by_security: Dict[UUID, List[TaxLot]] = {}
        for lot in self._lots.values():
            lots_by_security.setdefault(lot.security_id, []).append(lot)
        for security_id, lots in lots_by_security.items():
            sorted_lots = sorted(lots, key=lambda l: (l.acquisition_date, l.fifo_rank))
            expected_rank = 1
            for lot in sorted_lots:
                if lot.fifo_rank != expected_rank:
                    errors.append(f"Security {security_id}: Expected rank {expected_rank}, "
                                   f"got {lot.fifo_rank} for lot {lot.lot_id}")
                expected_rank += 1
        for lot in self._lots.values():
            disposed_qty = sum(d.quantity for d in self._disposals if d.lot_id == lot.lot_id)
            # For split-adjusted lots, disposal qty is in pre-split units.
            # Convert to current units for comparison.
            if lot.split_factor != Decimal('1') and not lot.is_bonus:
                disposed_qty_adjusted = disposed_qty * lot.split_factor
            else:
                disposed_qty_adjusted = disposed_qty
            expected_remaining = lot.quantity - disposed_qty_adjusted
            if abs(lot.remaining_quantity - expected_remaining) > Decimal('0.0001'):
                errors.append(f"Lot {lot.lot_id}: Remaining quantity mismatch. "
                               f"Expected {expected_remaining}, got {lot.remaining_quantity}")
        return errors
