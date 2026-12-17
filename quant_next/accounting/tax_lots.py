"""FIFO tax lot ledger for dematerialized securities.

Stage 2A-1 (final):
- Holding period per ITD: counted from acquisition through the day immediately
  preceding transfer. First LTCG transfer date = 12-month anniversary + 2 days.
- Each Disposal records the split factor applicable at its own execution time,
  so FIFO validation reconciles mixed share-unit histories correctly.
- Split application requires a stable action_id (idempotent production API).
  adjust_for_split_unchecked() is the explicit low-level, non-idempotent path.
- adjust_for_corporate_action() is a SPLIT-ONLY compatibility wrapper.
- Bonus shares are separate lots with allotment-date holding periods.
  Subsequent stock splits apply to ALL lots of the same security, including
  bonus lots (same ISIN). Bonus lot acquisition date and zero cost are preserved.
- Monetary cost-basis invariants and historical Disposal records are immutable.

PERSISTENCE (issue 6):
    Corporate-action deduplication state (_applied_ca_actions) and bonus
    reference state (_bonus_refs) are IN-MEMORY by default. Export/restore
    hooks are provided: applied_corporate_actions(), restore_applied_corporate_actions(),
    bonus_action_references(), restore_bonus_action_references().

    The repository contains DurableEventStore and EventJournal
    (quant_next/persistence/) which provide append-only crash-recovery
    journals. Integration with these stores for CA dedup is deferred to
    Batch 2A-2 or later — this batch provides the hooks but does not wire
    them into the journal. Callers MUST use the export/restore hooks or
    acknowledge_durable_dedup() to prevent duplicate application on restart.
    A warning is logged on every split applied without durable acknowledgement.

All other public methods, signatures, idempotency guards, FIFO ordering,
thread-safety, Decimal precision and cost allocation are preserved.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional, Dict, Tuple, Any
from uuid import UUID, uuid4
from dataclasses import dataclass, field, replace
import logging
import threading
import calendar
import re

from quant_next.core.enums import TaxLotMethod, HoldingPeriod
from quant_next.core.exceptions import TaxLotError, InsufficientFundsError

logger = logging.getLogger(__name__)


def _add_months(d: date, months: int) -> date:
    """Add calendar months, clamping day to the target month's last valid day."""
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    max_day = calendar.monthrange(year, month)[1]
    day = min(d.day, max_day)
    return date(year, month, day)


def is_long_term_holding(acquisition_date: date, disposal_date: date) -> bool:
    """True if holding exceeds 12 calendar months per ITD guidance.

    Holding covers acquisition_date through (disposal_date - 1 day) inclusive.
    Exactly 12 months is SHORT_TERM; the first LTCG transfer date is the
    12-month anniversary plus two days.

    Examples:
        Acquired 15-Jan-2024: transfer 16-Jan-2025 -> STCG; 17-Jan-2025 -> LTCG
        Acquired 29-Feb-2024: transfer 1-Mar-2025  -> STCG; 2-Mar-2025  -> LTCG
        Acquired 31-Jan-2024: transfer 1-Feb-2025  -> STCG; 2-Feb-2025  -> LTCG
        Acquired 1-Jan-2020:  transfer 2-Jan-2021  -> STCG; 3-Jan-2021  -> LTCG
    """
    anniversary = _add_months(acquisition_date, 12)
    first_ltcg_transfer_date = anniversary + timedelta(days=2)
    return disposal_date >= first_ltcg_transfer_date


def days_until_ltcg(acquisition_date: date, as_of: date) -> int:
    """Days until a transfer on as_of would qualify as LTCG (0 == qualifies today)."""
    anniversary = _add_months(acquisition_date, 12)
    first_ltcg_transfer_date = anniversary + timedelta(days=2)
    return (first_ltcg_transfer_date - as_of).days


@dataclass(frozen=True)
class TaxLot:
    """Immutable tax lot representing a specific acquisition.

    quantity / remaining_quantity are expressed in the CURRENT share basis
    (i.e. after all applied splits). original_quantity recovers the pre-split
    acquisition quantity. Monetary fields are never changed by splits.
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

    def __post_init__(self) -> None:
        if not isinstance(self.lot_id, UUID) or not isinstance(self.security_id, UUID):
            raise TypeError("tax lot and security IDs must be UUIDs")
        if type(self.acquisition_date) is not date:
            raise TypeError("acquisition_date must be a datetime.date")
        if not isinstance(self.fifo_rank, int) or isinstance(self.fifo_rank, bool) or self.fifo_rank < 1:
            raise ValueError("fifo_rank must be a positive integer")
        for name, value, allow_zero in (
            ("acquisition_price", self.acquisition_price, True),
            ("quantity", self.quantity, False),
            ("remaining_quantity", self.remaining_quantity, True),
            ("acquisition_costs", self.acquisition_costs, True),
            ("disposed_cost_basis", self.disposed_cost_basis, True),
            ("split_factor", self.split_factor, False),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
            if value < 0 or (not allow_zero and value == 0):
                qualifier = "non-negative" if allow_zero else "positive"
                raise ValueError(f"{name} must be {qualifier}")
        if self.remaining_quantity > self.quantity:
            raise ValueError("remaining_quantity cannot exceed quantity")
        if self.disposed_cost_basis > self.total_acquisition_cost:
            raise ValueError("disposed_cost_basis cannot exceed total acquisition cost")
        if not isinstance(self.stt_paid_on_acquisition, bool):
            raise TypeError("stt_paid_on_acquisition must be a boolean")
        if not isinstance(self.is_bonus, bool):
            raise TypeError("is_bonus must be a boolean")
        if self.reference_id is not None and (
            not isinstance(self.reference_id, str) or not self.reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")

    @property
    def total_acquisition_cost(self) -> Decimal:
        """Exact total acquisition cost. Unchanged by splits."""
        return (self.acquisition_price * self.quantity) + self.acquisition_costs

    @property
    def cost_basis_per_unit(self) -> Decimal:
        """Display-only rounded cost basis per remaining unit."""
        if self.remaining_quantity <= 0:
            return Decimal('0')
        return (self.total_cost_basis / self.remaining_quantity).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )

    @property
    def total_cost_basis(self) -> Decimal:
        """Exact monetary cost basis of remaining shares.

        Invariant: total_acquisition_cost == disposed_cost_basis + total_cost_basis
        """
        return self.total_acquisition_cost - self.disposed_cost_basis

    @property
    def original_quantity(self) -> Decimal:
        """Acquisition quantity before any split adjustments."""
        if self.split_factor == Decimal('1'):
            return self.quantity
        return self.quantity / self.split_factor

    def holding_period_days(self, as_of: date) -> int:
        return (as_of - self.acquisition_date).days

    def holding_period_classification(self, as_of: date) -> HoldingPeriod:
        if is_long_term_holding(self.acquisition_date, as_of):
            return HoldingPeriod.LONG_TERM
        return HoldingPeriod.SHORT_TERM

    def days_to_ltcg(self, as_of: date) -> int:
        return days_until_ltcg(self.acquisition_date, as_of)

    def is_fully_disposed(self) -> bool:
        return self.remaining_quantity <= Decimal('0')


@dataclass(frozen=True)
class Disposal:
    """Immutable record of a disposal from a tax lot.

    quantity and proceeds_per_unit are in the share basis / price basis that
    applied AT THE TIME of the disposal. split_factor_at_disposal records the
    lot's cumulative split factor at that moment so the quantity can later be
    reconciled into any other share basis without mutating this record.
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
    split_factor_at_disposal: Decimal = Decimal('1')

    def __post_init__(self):
        if not isinstance(self.disposal_id, UUID) or not isinstance(self.lot_id, UUID):
            raise TypeError("disposal and lot IDs must be UUIDs")
        if type(self.disposal_date) is not date:
            raise TypeError("disposal_date must be a datetime.date")
        if not isinstance(self.holding_period, HoldingPeriod):
            raise TypeError("holding_period must be a HoldingPeriod")
        for name, value in (
            ("quantity", self.quantity),
            ("proceeds_per_unit", self.proceeds_per_unit),
            ("disposal_costs", self.disposal_costs),
            ("realized_gain_loss", self.realized_gain_loss),
            ("split_factor_at_disposal", self.split_factor_at_disposal),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.proceeds_per_unit < 0:
            raise ValueError("proceeds_per_unit must be non-negative")
        if self.disposal_costs < 0:
            raise ValueError("disposal_costs must be non-negative")
        if self.split_factor_at_disposal <= 0:
            raise ValueError("split_factor_at_disposal must be positive")
        if self.reference_id is not None and (
            not isinstance(self.reference_id, str) or not self.reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")

    @property
    def total_proceeds(self) -> Decimal:
        return self.proceeds_per_unit * self.quantity

    @property
    def cost_basis(self) -> Decimal:
        return self.total_proceeds - self.realized_gain_loss - self.disposal_costs

    def quantity_in_basis(self, target_split_factor: Decimal) -> Decimal:
        """Express this disposal's quantity in another share basis."""
        at = self.split_factor_at_disposal
        if at == 0:
            at = Decimal('1')
        return self.quantity * (target_split_factor / at)


class TaxLotLedger:
    """FIFO tax lot ledger for dematerialized securities.

    Invariants:
    - Lots are never deleted, only marked fully disposed.
    - FIFO ordering strictly enforced by fifo_rank.
    - Every disposal creates an immutable Disposal record.
    - Split adjustments preserve monetary cost basis. Explicit source-backed
      demerger allocations may reallocate only the remaining cost basis between
      parent and successor lots; prior disposal basis remains immutable.
    - Historical Disposal records are never mutated; basis reconciliation is
      computed from split_factor_at_disposal.
    - Stock splits apply to ALL lots of a security, including bonus lots.
    """

    def __init__(self, lot_method: TaxLotMethod = TaxLotMethod.FIFO):
        if lot_method != TaxLotMethod.FIFO:
            raise TaxLotError("Only FIFO method is currently supported for Indian demat securities")

        self.lot_method = lot_method
        self._lock = threading.RLock()
        self._acq_refs: Dict[str, Tuple[Tuple, UUID]] = {}
        self._disp_refs: Dict[str, Tuple[Tuple, List[UUID]]] = {}
        self._applied_ca_actions: Dict[str, Tuple[Tuple, int]] = {}
        self._bonus_refs: Dict[str, Tuple[Tuple, List[UUID]]] = {}
        self._demerger_refs: Dict[str, Tuple[Tuple, List[UUID]]] = {}
        self._lots: Dict[UUID, TaxLot] = {}
        self._disposals: List[Disposal] = []
        self._fifo_counters: Dict[UUID, int] = {}
        self._acquisition_history: List[TaxLot] = []
        self._durable_dedup_acknowledged = False

    # ------------------------------------------------------------------
    # Persistence boundary (issue 6)
    # ------------------------------------------------------------------
    def acknowledge_durable_dedup(self) -> None:
        """Caller asserts it persists/restores action dedup state durably.

        Suppresses the in-memory-only warning. Does NOT create persistence.
        """
        with self._lock:
            self._durable_dedup_acknowledged = True

    def applied_corporate_actions(self) -> Dict[str, Dict[str, Any]]:
        """Serializable snapshot of applied split actions for caller persistence."""
        with self._lock:
            out: Dict[str, Dict[str, Any]] = {}
            for action_id, (payload, count) in self._applied_ca_actions.items():
                sec, num, den = payload
                out[action_id] = {
                    "security_id": str(sec),
                    "ratio_numerator": num,
                    "ratio_denominator": den,
                    "lots_adjusted": count,
                }
            return out

    def restore_applied_corporate_actions(self, snapshot: Dict[str, Dict[str, Any]]) -> int:
        """Rehydrate split dedup state from a caller-owned durable record.

        Must be called BEFORE replaying actions after a restart, otherwise
        previously applied splits would be applied again.
        """
        if not isinstance(snapshot, dict):
            raise TypeError("corporate-action snapshot must be a dictionary")
        pending: Dict[str, Tuple[Tuple, int]] = {}
        with self._lock:
            for action_id, rec in snapshot.items():
                if not isinstance(action_id, str) or not action_id.strip():
                    raise TaxLotError("restored corporate-action ID must be non-empty")
                if not isinstance(rec, dict):
                    raise TaxLotError(f"corporate-action record {action_id!r} must be a dictionary")
                if action_id in self._demerger_refs:
                    raise TaxLotError(
                        f"corporate-action ID {action_id!r} is already registered as a demerger"
                    )
                security_raw = rec.get("security_id")
                if not isinstance(security_raw, str):
                    raise TaxLotError("restored split security_id must be a UUID string")
                try:
                    security_id = UUID(security_raw)
                except ValueError as exc:
                    raise TaxLotError("restored split security_id is invalid") from exc
                numerator, denominator, lots_adjusted = (
                    rec.get("ratio_numerator"),
                    rec.get("ratio_denominator"),
                    rec.get("lots_adjusted"),
                )
                if any(
                    isinstance(value, bool) or not isinstance(value, int)
                    for value in (numerator, denominator, lots_adjusted)
                ):
                    raise TaxLotError("restored split ratios and lots_adjusted must be integers")
                if numerator <= 0 or denominator <= 0 or lots_adjusted < 0:
                    raise TaxLotError("restored split ratios must be positive and lot count non-negative")
                payload = (security_id, numerator, denominator)
                restored_record = (payload, lots_adjusted)
                existing = self._applied_ca_actions.get(action_id)
                if existing is not None and existing != restored_record:
                    raise TaxLotError(f"conflicting restored split reference {action_id!r}")
                if action_id in pending and pending[action_id] != restored_record:
                    raise TaxLotError(f"conflicting duplicate split reference {action_id!r}")
                pending[action_id] = restored_record
            self._applied_ca_actions.update(pending)
            self._durable_dedup_acknowledged = True
        return len(pending)

    def bonus_action_references(self) -> Dict[str, Dict[str, Any]]:
        """Serializable snapshot of bonus action references."""
        with self._lock:
            out: Dict[str, Dict[str, Any]] = {}
            for ref, (payload, lot_ids) in self._bonus_refs.items():
                sec, allot, num, den, fv = payload
                out[ref] = {
                    "security_id": str(sec),
                    "allotment_date": allot.isoformat(),
                    "ratio_numerator": num,
                    "ratio_denominator": den,
                    "face_value": str(fv),
                    "lot_ids": [str(i) for i in lot_ids],
                }
            return out

    def restore_bonus_action_references(self, snapshot: Dict[str, Dict[str, Any]]) -> int:
        """Rehydrate bonus reference state from caller-owned durable record.

        Must be called BEFORE replaying bonus actions after restart.
        Prevents duplicate bonus lot creation on replay.
        """
        if not isinstance(snapshot, dict):
            raise TypeError("bonus-action snapshot must be a dictionary")
        pending: Dict[str, Tuple[Tuple, List[UUID]]] = {}
        with self._lock:
            for ref, rec in snapshot.items():
                if not isinstance(ref, str) or not ref.strip():
                    raise TaxLotError("restored bonus reference must be non-empty")
                if not isinstance(rec, dict):
                    raise TaxLotError(f"bonus record {ref!r} must be a dictionary")
                security_raw = rec.get("security_id")
                allotment_raw = rec.get("allotment_date")
                if not isinstance(security_raw, str) or not isinstance(allotment_raw, str):
                    raise TaxLotError("restored bonus security and allotment date must be strings")
                try:
                    security_id = UUID(security_raw)
                    allotment_date = date.fromisoformat(allotment_raw)
                except ValueError as exc:
                    raise TaxLotError("restored bonus security or date is invalid") from exc
                numerator, denominator = rec.get("ratio_numerator"), rec.get("ratio_denominator")
                if any(
                    isinstance(value, bool) or not isinstance(value, int)
                    or value <= 0
                    for value in (numerator, denominator)
                ):
                    raise TaxLotError("restored bonus ratios must be positive integers")
                face_raw = rec.get("face_value")
                if not isinstance(face_raw, str):
                    raise TaxLotError("restored bonus face_value must be a Decimal string")
                try:
                    face_value = Decimal(face_raw)
                except Exception as exc:
                    raise TaxLotError("restored bonus face_value is invalid") from exc
                if not face_value.is_finite() or face_value < 0:
                    raise TaxLotError("restored bonus face_value must be finite and non-negative")
                raw_lot_ids = rec.get("lot_ids", [])
                if not isinstance(raw_lot_ids, list) or any(not isinstance(item, str) for item in raw_lot_ids):
                    raise TaxLotError("restored bonus lot_ids must be a list of UUID strings")
                try:
                    lot_ids = [UUID(item) for item in raw_lot_ids]
                except ValueError as exc:
                    raise TaxLotError("restored bonus lot_ids contain an invalid UUID") from exc
                if len(set(lot_ids)) != len(lot_ids) or any(item not in self._lots for item in lot_ids):
                    raise TaxLotError("restored bonus lot_ids must be unique existing tax lots")
                payload = (security_id, allotment_date, numerator, denominator, face_value)
                restored_record = (payload, lot_ids)
                existing = self._bonus_refs.get(ref)
                if existing is not None and existing != restored_record:
                    raise TaxLotError(f"conflicting restored bonus reference {ref!r}")
                pending[ref] = restored_record
            self._bonus_refs.update(pending)
        return len(pending)

    def demerger_action_references(self) -> Dict[str, Dict[str, Any]]:
        """Serializable dedup snapshot for source-attributed demerger actions."""
        with self._lock:
            out: Dict[str, Dict[str, Any]] = {}
            for action_id, (payload, child_lot_ids) in self._demerger_refs.items():
                (
                    source_security_id, target_security_id, effective_date,
                    ratio_numerator, ratio_denominator, allocation_pct,
                    child_acquisition_date, child_stt_paid, eligible_lot_ids,
                    source_id, source_sha256,
                ) = payload
                out[action_id] = {
                    "source_security_id": str(source_security_id),
                    "target_security_id": str(target_security_id),
                    "effective_date": effective_date.isoformat(),
                    "ratio_numerator": ratio_numerator,
                    "ratio_denominator": ratio_denominator,
                    "child_cost_allocation_pct": str(allocation_pct),
                    "child_acquisition_date": child_acquisition_date.isoformat(),
                    "child_stt_paid": child_stt_paid,
                    "eligible_lot_ids": [str(value) for value in eligible_lot_ids],
                    "source_id": source_id,
                    "source_sha256": source_sha256,
                    "child_lot_ids": [str(value) for value in child_lot_ids],
                }
            return out

    def restore_demerger_action_references(
        self, snapshot: Dict[str, Dict[str, Any]]
    ) -> int:
        """Restore caller-persisted demerger dedup state after lots are restored."""
        if not isinstance(snapshot, dict):
            raise TypeError("demerger-action snapshot must be a dictionary")
        pending: Dict[str, Tuple[Tuple, List[UUID]]] = {}
        with self._lock:
            for action_id, record in snapshot.items():
                if not isinstance(action_id, str) or not action_id.strip():
                    raise TaxLotError("restored demerger action ID must be non-empty")
                if not isinstance(record, dict):
                    raise TaxLotError(f"demerger record {action_id!r} must be a dictionary")
                if action_id in self._applied_ca_actions:
                    raise TaxLotError(
                        f"corporate-action ID {action_id!r} is already registered as a split"
                    )

                def required_uuid(name: str) -> UUID:
                    raw = record.get(name)
                    if not isinstance(raw, str):
                        raise TaxLotError(f"restored demerger {name} must be a UUID string")
                    try:
                        return UUID(raw)
                    except ValueError as exc:
                        raise TaxLotError(f"restored demerger {name} is invalid") from exc

                def required_date(name: str) -> date:
                    raw = record.get(name)
                    if not isinstance(raw, str):
                        raise TaxLotError(f"restored demerger {name} must be an ISO date string")
                    try:
                        return date.fromisoformat(raw)
                    except ValueError as exc:
                        raise TaxLotError(f"restored demerger {name} is invalid") from exc

                numerator = record.get("ratio_numerator")
                denominator = record.get("ratio_denominator")
                if any(
                    isinstance(value, bool) or not isinstance(value, int) or value <= 0
                    for value in (numerator, denominator)
                ):
                    raise TaxLotError("restored demerger ratios must be positive integers")
                allocation_raw = record.get("child_cost_allocation_pct")
                if not isinstance(allocation_raw, str):
                    raise TaxLotError("restored demerger allocation percentage must be a Decimal string")
                try:
                    allocation_pct = Decimal(allocation_raw)
                except Exception as exc:
                    raise TaxLotError("restored demerger allocation percentage is invalid") from exc
                if (
                    not allocation_pct.is_finite()
                    or not Decimal("0") <= allocation_pct <= Decimal("1")
                ):
                    raise TaxLotError("restored demerger allocation percentage must be finite and in [0, 1]")
                child_stt_paid = record.get("child_stt_paid")
                if not isinstance(child_stt_paid, bool):
                    raise TaxLotError("restored demerger child_stt_paid must be a boolean")
                source_id = record.get("source_id")
                source_sha256 = record.get("source_sha256")
                if not isinstance(source_id, str) or not source_id.strip():
                    raise TaxLotError("restored demerger source_id must be non-empty")
                if not isinstance(source_sha256, str) or not re.fullmatch(
                    r"[0-9a-fA-F]{64}", source_sha256
                ):
                    raise TaxLotError("restored demerger source_sha256 must be a SHA-256 digest")
                eligible_raw = record.get("eligible_lot_ids")
                if not isinstance(eligible_raw, list) or any(not isinstance(item, str) for item in eligible_raw):
                    raise TaxLotError("restored demerger eligible_lot_ids must be a list of UUID strings")
                child_raw = record.get("child_lot_ids", [])
                if not isinstance(child_raw, list) or any(not isinstance(item, str) for item in child_raw):
                    raise TaxLotError("restored demerger child_lot_ids must be a list of UUID strings")
                try:
                    eligible_ids = tuple(UUID(value) for value in eligible_raw)
                    child_lot_ids = [UUID(value) for value in child_raw]
                except ValueError as exc:
                    raise TaxLotError("restored demerger lot IDs contain an invalid UUID") from exc
                if not eligible_ids or len(set(eligible_ids)) != len(eligible_ids):
                    raise TaxLotError("restored demerger eligible lot IDs must be non-empty and unique")
                if len(set(child_lot_ids)) != len(child_lot_ids):
                    raise TaxLotError("restored demerger child lot IDs must be unique")
                if any(value not in self._lots for value in eligible_ids + tuple(child_lot_ids)):
                    raise TaxLotError(
                        f"cannot restore demerger {action_id!r}; referenced lots are missing"
                    )
                payload = (
                    required_uuid("source_security_id"),
                    required_uuid("target_security_id"),
                    required_date("effective_date"),
                    numerator,
                    denominator,
                    allocation_pct,
                    required_date("child_acquisition_date"),
                    child_stt_paid,
                    eligible_ids,
                    source_id,
                    source_sha256.lower(),
                )
                existing = self._demerger_refs.get(action_id)
                if existing is not None and existing != (payload, child_lot_ids):
                    raise TaxLotError(
                        f"conflicting restored demerger reference {action_id!r}"
                    )
                pending[action_id] = (payload, child_lot_ids)
            self._demerger_refs.update(pending)
            self._durable_dedup_acknowledged = True
        return len(pending)

    def apply_demerger(
        self,
        *,
        action_id: str,
        source_security_id: UUID,
        successor_security_id: UUID,
        effective_date: date,
        ratio_numerator: int,
        ratio_denominator: int,
        child_cost_allocation_pct: Decimal,
        child_acquisition_date: date,
        child_stt_paid: bool,
        eligible_source_lot_ids: List[UUID],
        source_id: str,
        source_sha256: str,
    ) -> List[TaxLot]:
        """Apply an explicitly sourced demerger to eligible open tax lots.

        The operator must supply the official child-cost allocation and the
        tax treatment inputs (child acquisition date and STT status). No
        statutory percentage, holding-period rule, or STT treatment is guessed.

        Only un-disposed share quantity and its remaining basis are transformed.
        Existing disposed_cost_basis and immutable Disposal events are retained.
        The successor lot's basis is allocated from the source lot's remaining
        basis; the parent keeps the complementary residual. Action retries are
        idempotent within this ledger instance and can be snapshotted/restored
        through demerger_action_references().
        """
        if not isinstance(action_id, str) or not action_id.strip():
            raise TaxLotError("demerger action_id is required")
        if not isinstance(source_id, str) or not source_id.strip():
            raise TaxLotError("demerger source_id is required")
        if not isinstance(source_sha256, str) or not re.fullmatch(
            r"[0-9a-fA-F]{64}", source_sha256
        ):
            raise TaxLotError("demerger source_sha256 must be a 64-character SHA-256 digest")
        if not isinstance(source_security_id, UUID) or not isinstance(successor_security_id, UUID):
            raise TypeError("demerger security IDs must be UUIDs")
        if type(effective_date) is not date or type(child_acquisition_date) is not date:
            raise TypeError("demerger dates must be datetime.date values")
        if source_security_id == successor_security_id:
            raise TaxLotError("demerger source and successor securities must differ")
        if (
            isinstance(ratio_numerator, bool) or not isinstance(ratio_numerator, int)
            or isinstance(ratio_denominator, bool) or not isinstance(ratio_denominator, int)
            or ratio_numerator <= 0 or ratio_denominator <= 0
        ):
            raise TaxLotError("demerger ratio numerator and denominator must be positive integers")
        if not isinstance(child_cost_allocation_pct, Decimal) or not child_cost_allocation_pct.is_finite():
            raise TaxLotError("child_cost_allocation_pct must be a finite Decimal")
        allocation_pct = child_cost_allocation_pct
        if not Decimal("0") <= allocation_pct <= Decimal("1"):
            raise TaxLotError("child_cost_allocation_pct must be in [0, 1]")
        if not isinstance(child_stt_paid, bool):
            raise TaxLotError("child_stt_paid must be an explicit boolean")
        if not isinstance(eligible_source_lot_ids, (list, tuple)) or not eligible_source_lot_ids:
            raise TaxLotError("eligible_source_lot_ids must be explicitly supplied")
        if any(not isinstance(lot_id, UUID) for lot_id in eligible_source_lot_ids):
            raise TaxLotError("eligible_source_lot_ids must contain UUID values")
        if len(set(eligible_source_lot_ids)) != len(eligible_source_lot_ids):
            raise TaxLotError("duplicate eligible source lot IDs are not allowed")

        payload = (
            source_security_id,
            successor_security_id,
            effective_date,
            int(ratio_numerator),
            int(ratio_denominator),
            allocation_pct,
            child_acquisition_date,
            child_stt_paid,
            tuple(eligible_source_lot_ids),
            source_id,
            source_sha256.lower(),
        )
        with self._lock:
            if action_id in self._applied_ca_actions:
                raise TaxLotError(
                    f"corporate-action ID {action_id!r} is already registered as a split"
                )
            existing = self._demerger_refs.get(action_id)
            if existing is not None:
                if existing[0] != payload:
                    raise TaxLotError(
                        f"demerger action {action_id!r} already recorded with a different payload"
                    )
                return [self._lots[lot_id] for lot_id in existing[1]]

            source_lots = []
            for lot_id in eligible_source_lot_ids:
                lot = self._lots.get(lot_id)
                if lot is None:
                    raise TaxLotError(f"eligible source lot {lot_id} does not exist")
                if lot.security_id != source_security_id:
                    raise TaxLotError(
                        f"eligible lot {lot_id} belongs to {lot.security_id}, "
                        f"not source security {source_security_id}"
                    )
                if lot.acquisition_date >= effective_date:
                    raise TaxLotError(
                        f"eligible lot {lot_id} was not acquired before the demerger effective date"
                    )
                if lot.remaining_quantity <= 0:
                    raise TaxLotError(f"eligible source lot {lot_id} has no remaining quantity")
                if lot.total_cost_basis < 0:
                    raise TaxLotError(f"eligible source lot {lot_id} has negative remaining cost basis")
                source_lots.append(lot)

            ratio = Decimal(ratio_numerator) / Decimal(ratio_denominator)
            planned_parent_lots: Dict[UUID, TaxLot] = {}
            planned_child_lots: List[TaxLot] = []
            next_target_rank = self._fifo_counters.get(successor_security_id, 0)

            for source_lot in source_lots:
                remaining_basis = source_lot.total_cost_basis
                child_quantity = source_lot.remaining_quantity * ratio
                child_basis = remaining_basis * allocation_pct
                parent_remaining_basis = remaining_basis - child_basis

                # Preserve prior disposal basis exactly, while reallocating only
                # the un-disposed source-lot basis. The parent lot's total
                # acquisition cost includes both historical disposal basis and
                # the new parent-side remaining basis.
                parent_total_basis = source_lot.disposed_cost_basis + parent_remaining_basis
                parent_unit_cost = parent_total_basis / source_lot.quantity
                updated_parent = replace(
                    source_lot,
                    acquisition_price=parent_unit_cost,
                    acquisition_costs=Decimal("0"),
                )
                if (
                    updated_parent.total_acquisition_cost
                    != source_lot.disposed_cost_basis + parent_remaining_basis
                    or updated_parent.disposed_cost_basis != source_lot.disposed_cost_basis
                ):
                    raise TaxLotError(
                        f"demerger parent cost allocation failed for lot {source_lot.lot_id}"
                    )
                planned_parent_lots[source_lot.lot_id] = updated_parent

                if child_quantity > 0:
                    next_target_rank += 1
                    child_unit_cost = child_basis / child_quantity
                    child_lot = TaxLot(
                        lot_id=uuid4(),
                        security_id=successor_security_id,
                        acquisition_date=child_acquisition_date,
                        acquisition_price=child_unit_cost,
                        quantity=child_quantity,
                        remaining_quantity=child_quantity,
                        acquisition_costs=Decimal("0"),
                        stt_paid_on_acquisition=child_stt_paid,
                        fifo_rank=next_target_rank,
                        reference_id=f"{action_id}:{source_lot.lot_id}",
                        disposed_cost_basis=Decimal("0"),
                        split_factor=Decimal("1"),
                        is_bonus=False,
                    )
                    if child_lot.total_cost_basis != child_basis:
                        raise TaxLotError(
                            f"demerger successor cost allocation failed for lot {source_lot.lot_id}"
                        )
                    planned_child_lots.append(child_lot)

            # All lots and costs are checked before the first mutation.
            for lot_id, updated_parent in planned_parent_lots.items():
                self._lots[lot_id] = updated_parent
            for child_lot in planned_child_lots:
                self._lots[child_lot.lot_id] = child_lot
                self._acquisition_history.append(child_lot)
            if planned_child_lots:
                self._fifo_counters[successor_security_id] = next_target_rank

            child_ids = [lot.lot_id for lot in planned_child_lots]
            self._demerger_refs[action_id] = (payload, child_ids)
            if not self._durable_dedup_acknowledged:
                logger.warning(
                    "Demerger action %s recorded in-memory only. Persist "
                    "demerger_action_references() and restore before replay.",
                    action_id,
                )
            logger.info(
                "Demerger %s allocated %.4f%% of remaining basis from %s to %s "
                "across %d source lots",
                action_id,
                float(allocation_pct * Decimal("100")),
                source_security_id,
                successor_security_id,
                len(planned_child_lots),
            )
            return list(planned_child_lots)

    # ------------------------------------------------------------------
    # Acquisitions
    # ------------------------------------------------------------------
    def acquire(self, security_id: UUID, acquisition_date: date,
                price: Decimal, quantity: Decimal,
                acquisition_costs: Decimal = Decimal('0'),
                stt_paid: bool = True,
                reference_id: Optional[str] = None) -> TaxLot:
        """Record acquisition of securities."""
        if not isinstance(security_id, UUID):
            raise TypeError("security_id must be a UUID")
        if type(acquisition_date) is not date:
            raise TypeError("acquisition_date must be a datetime.date")
        for name, value in (
            ("price", price),
            ("quantity", quantity),
            ("acquisition_costs", acquisition_costs),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise TaxLotError(f"{name} must be a finite Decimal")
        if quantity <= 0:
            raise TaxLotError(f"Quantity must be positive, got {quantity}")
        if price < 0:
            raise TaxLotError(f"Price cannot be negative, got {price}")
        if acquisition_costs < 0:
            raise TaxLotError(f"Acquisition costs cannot be negative, got {acquisition_costs}")
        if not isinstance(stt_paid, bool):
            raise TypeError("stt_paid must be a boolean")
        if reference_id is not None and (
            not isinstance(reference_id, str) or not reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")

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

    # ------------------------------------------------------------------
    # Bonus issues
    # ------------------------------------------------------------------
    def create_bonus_lots(self, security_id: UUID, allotment_date: date,
                          bonus_ratio_numerator: int, bonus_ratio_denominator: int,
                          source_lot_ids: Optional[List[UUID]] = None,
                          face_value: Decimal = Decimal('0'),
                          reference_id: Optional[str] = None) -> List[TaxLot]:
        """Create separate tax lots for bonus shares.

        Bonus holding period starts on allotment_date (NOT the original
        acquisition date). Cost basis is face_value (typically 0).

        Idempotency: same reference_id + identical payload returns the
        previously created lots. Same reference_id + different payload raises
        TaxLotError. The reference is recorded even when zero lots result, so
        a retry cannot later create unintended lots.

        All source_lot_ids are validated before any state is mutated.
        """
        if not isinstance(security_id, UUID):
            raise TypeError("security_id must be a UUID")
        if type(allotment_date) is not date:
            raise TypeError("allotment_date must be a datetime.date")
        for name, value in (
            ("bonus_ratio_numerator", bonus_ratio_numerator),
            ("bonus_ratio_denominator", bonus_ratio_denominator),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise TaxLotError(f"{name} must be a positive integer")
        if not isinstance(face_value, Decimal) or not face_value.is_finite() or face_value < 0:
            raise TaxLotError("face_value must be a finite non-negative Decimal")
        if source_lot_ids is not None:
            if not isinstance(source_lot_ids, (list, tuple)):
                raise TypeError("source_lot_ids must be a list or tuple of UUIDs")
            if any(not isinstance(lot_id, UUID) for lot_id in source_lot_ids):
                raise TypeError("source_lot_ids must contain UUID values")
        if reference_id is not None and (
            not isinstance(reference_id, str) or not reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")

        payload = (security_id, allotment_date, bonus_ratio_numerator,
                   bonus_ratio_denominator, face_value)
        multiplier = Decimal(bonus_ratio_numerator) / Decimal(bonus_ratio_denominator)

        with self._lock:
            if reference_id is not None and reference_id in self._bonus_refs:
                prev_payload, prev_ids = self._bonus_refs[reference_id]
                if prev_payload != payload:
                    raise TaxLotError(
                        f"Bonus reference {reference_id!r} already recorded with a "
                        f"different payload (accounting integrity violation)")
                return [self._lots[i] for i in prev_ids if i in self._lots]

            # Validate ALL sources before mutating anything.
            if source_lot_ids is not None:
                seen: set = set()
                for lid in source_lot_ids:
                    if lid in seen:
                        raise TaxLotError(f"Duplicate source lot id {lid} in bonus action")
                    seen.add(lid)
                    if lid not in self._lots:
                        raise TaxLotError(f"Source lot {lid} does not exist")
                    if self._lots[lid].security_id != security_id:
                        raise TaxLotError(
                            f"Source lot {lid} belongs to security "
                            f"{self._lots[lid].security_id}, not {security_id}")
                source_lots = [self._lots[lid] for lid in source_lot_ids
                               if not self._lots[lid].is_fully_disposed()]
            else:
                source_lots = [l for l in self._lots.values()
                               if l.security_id == security_id and not l.is_fully_disposed()]

            source_lots.sort(key=lambda lot: (lot.fifo_rank, lot.lot_id.hex))
            planned_bonus_lots: List[TaxLot] = []
            next_fifo_rank = self._fifo_counters.get(security_id, 0)
            for src in source_lots:
                bonus_qty = src.remaining_quantity * multiplier
                if not bonus_qty.is_finite():
                    raise TaxLotError(
                        f"bonus ratio produced a non-finite quantity for source lot {src.lot_id}"
                    )
                if bonus_qty <= 0:
                    continue

                next_fifo_rank += 1
                try:
                    bonus_lot = TaxLot(
                        lot_id=uuid4(), security_id=security_id,
                        acquisition_date=allotment_date,
                        acquisition_price=face_value,
                        quantity=bonus_qty, remaining_quantity=bonus_qty,
                        acquisition_costs=Decimal('0'),
                        stt_paid_on_acquisition=False,
                        fifo_rank=next_fifo_rank,
                        reference_id=f"{reference_id}_bonus_{src.lot_id}" if reference_id else None,
                        is_bonus=True,
                    )
                except (ArithmeticError, ValueError, TypeError) as exc:
                    raise TaxLotError(
                        f"bonus lot construction failed for source lot {src.lot_id}: {exc}"
                    ) from exc
                planned_bonus_lots.append(bonus_lot)

            # Commit only after every generated lot has passed its invariants.
            for bonus_lot in planned_bonus_lots:
                self._lots[bonus_lot.lot_id] = bonus_lot
                self._acquisition_history.append(bonus_lot)
            if planned_bonus_lots:
                self._fifo_counters[security_id] = next_fifo_rank

            # Record reference even when zero lots were produced.
            if reference_id is not None:
                self._bonus_refs[reference_id] = (
                    payload, [bonus_lot.lot_id for bonus_lot in planned_bonus_lots])

        logger.info(f"Created {len(planned_bonus_lots)} bonus lots for {security_id} "
                    f"({bonus_ratio_numerator}:{bonus_ratio_denominator})")
        return planned_bonus_lots

    # ------------------------------------------------------------------
    # Disposals
    # ------------------------------------------------------------------
    def dispose(self, security_id: UUID, disposal_date: date,
                quantity: Decimal, proceeds_per_unit: Decimal,
                disposal_costs: Decimal = Decimal('0'),
                reference_id: Optional[str] = None) -> List[Disposal]:
        """Dispose of securities following FIFO ordering."""
        if not isinstance(security_id, UUID):
            raise TypeError("security_id must be a UUID")
        if type(disposal_date) is not date:
            raise TypeError("disposal_date must be a datetime.date")
        for name, value in (
            ("quantity", quantity),
            ("proceeds_per_unit", proceeds_per_unit),
            ("disposal_costs", disposal_costs),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise TaxLotError(f"{name} must be a finite Decimal")
        if quantity <= 0:
            raise TaxLotError(f"Disposal quantity must be positive, got {quantity}")
        if proceeds_per_unit < 0:
            raise TaxLotError(f"Proceeds cannot be negative, got {proceeds_per_unit}")
        if disposal_costs < 0:
            raise TaxLotError(f"disposal_costs cannot be negative, got {disposal_costs}")
        if reference_id is not None and (
            not isinstance(reference_id, str) or not reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")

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

                if dispose_from_lot == lot.remaining_quantity:
                    cost_basis = lot.total_cost_basis
                else:
                    # Use the remaining lot basis, not the original blended
                    # acquisition unit cost. This matters after an explicit
                    # corporate-action allocation reassigns basis while keeping
                    # historical disposal basis immutable.
                    remaining_unit_cost = lot.total_cost_basis / lot.remaining_quantity
                    cost_basis = (remaining_unit_cost * dispose_from_lot).quantize(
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
                    reference_id=reference_id,
                    split_factor_at_disposal=lot.split_factor)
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

    # ------------------------------------------------------------------
    # Splits
    # ------------------------------------------------------------------
    def adjust_for_split(self, security_id: UUID,
                         ratio_numerator: int, ratio_denominator: int,
                         action_id: str) -> int:
        """Idempotent production split API. action_id is REQUIRED.

        Same action_id + same payload returns the cached count without
        re-applying. Same action_id + different payload raises TaxLotError.
        Distinct action_ids apply independently (legitimate repeated splits).

        Applies to ALL lots of the security, including bonus lots.

        Dedup state is in-memory; see module PERSISTENCE documentation.
        """
        if not isinstance(action_id, str) or not action_id.strip():
            raise TaxLotError(
                "action_id must be a non-empty string for adjust_for_split(). Use "
                "adjust_for_split_unchecked() only for deliberate low-level replay."
            )
        return self._apply_split(
            security_id, ratio_numerator, ratio_denominator,
            action_id=action_id.strip(),
        )

    def adjust_for_split_unchecked(self, security_id: UUID,
                                   ratio_numerator: int,
                                   ratio_denominator: int) -> int:
        """LOW-LEVEL, NON-IDEMPOTENT split application.

        Applies the split every time it is called. Calling twice doubles twice.
        Intended only for controlled reconstruction/replay where the caller
        already guarantees exactly-once application.
        """
        logger.warning(
            "adjust_for_split_unchecked() applied %s:%s to %s WITHOUT idempotency "
            "protection; caller must guarantee exactly-once application",
            ratio_numerator, ratio_denominator, security_id,
        )
        return self._apply_split(security_id, ratio_numerator, ratio_denominator, None)

    def _apply_split(self, security_id: UUID, ratio_numerator: int,
                     ratio_denominator: int, action_id: Optional[str]) -> int:
        """Internal split implementation. Applies to ALL lots including bonus."""
        if not isinstance(security_id, UUID):
            raise TypeError("security_id must be a UUID")
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
            for value in (ratio_numerator, ratio_denominator)
        ):
            raise TaxLotError("Split ratio numerator and denominator must be positive integers")
        if action_id is not None and (
            not isinstance(action_id, str) or not action_id.strip()
        ):
            raise TaxLotError("action_id must be a non-empty string or None")

        payload = (security_id, ratio_numerator, ratio_denominator)

        with self._lock:
            if action_id is not None and action_id in self._demerger_refs:
                raise TaxLotError(
                    f"corporate-action ID {action_id!r} is already registered as a demerger"
                )
            if action_id is not None and action_id in self._applied_ca_actions:
                prev_payload, prev_count = self._applied_ca_actions[action_id]
                if prev_payload == payload:
                    logger.info(f"Split {action_id} already applied ({prev_count} lots), skipping")
                    return prev_count
                raise TaxLotError(
                    f"Action {action_id!r} already applied with ratio "
                    f"{prev_payload[1]}:{prev_payload[2]}, cannot reapply as "
                    f"{ratio_numerator}:{ratio_denominator}")

            if action_id is not None and not self._durable_dedup_acknowledged:
                logger.warning(
                    "Split action %s recorded in-memory only. Persist "
                    "applied_corporate_actions() and restore before replay, or call "
                    "acknowledge_durable_dedup() if dedup is guaranteed upstream.",
                    action_id)

            multiplier = Decimal(ratio_numerator) / Decimal(ratio_denominator)
            planned_updates = []

            # Validate every transformed lot before mutating the ledger. A
            # failure in any later lot must not leave earlier lots split.
            for lot_id, lot in self._lots.items():
                if lot.security_id != security_id:
                    continue

                new_qty = lot.quantity * multiplier
                new_remaining = lot.remaining_quantity * multiplier
                new_price = lot.acquisition_price / multiplier
                new_split_factor = lot.split_factor * multiplier

                try:
                    updated = replace(
                        lot,
                        quantity=new_qty,
                        remaining_quantity=new_remaining,
                        acquisition_price=new_price,
                        split_factor=new_split_factor,
                    )
                except (ArithmeticError, ValueError) as exc:
                    raise TaxLotError(
                        f"Split produced invalid financial state for lot {lot_id}: {exc}"
                    ) from exc

                if updated.total_acquisition_cost != lot.total_acquisition_cost:
                    raise TaxLotError(f"Split broke cost invariant for lot {lot_id}")
                if updated.disposed_cost_basis != lot.disposed_cost_basis:
                    raise TaxLotError(f"Split changed disposed_cost_basis for lot {lot_id}")
                planned_updates.append((lot_id, updated))

            for lot_id, updated in planned_updates:
                self._lots[lot_id] = updated
            adjusted = len(planned_updates)

            if action_id is not None:
                self._applied_ca_actions[action_id] = (payload, adjusted)

            logger.info(f"Split {ratio_numerator}:{ratio_denominator} for {security_id}: "
                        f"{adjusted} lots adjusted (action_id={action_id})")
            return adjusted

    def adjust_for_corporate_action(self, security_id: UUID,
                                    ratio_numerator: int,
                                    ratio_denominator: int,
                                    action_id: Optional[str] = None) -> int:
        """SPLIT-ONLY compatibility wrapper (restored public API).

        This method supports STOCK SPLITS ONLY. It does NOT implement bonus
        issues, rights issues, mergers, demergers or any other corporate action.
        For bonus issues use create_bonus_lots(). Other action types are
        deliberately unimplemented and must not be routed here.

        With action_id: delegates to the idempotent adjust_for_split().
        Without action_id: delegates to adjust_for_split_unchecked() and logs a
        warning — idempotency is NOT provided in that case.
        """
        if action_id is not None:
            return self.adjust_for_split(security_id, ratio_numerator,
                                         ratio_denominator, action_id=action_id)
        logger.warning(
            "adjust_for_corporate_action() called without action_id for %s; "
            "delegating to non-idempotent split path", security_id)
        return self.adjust_for_split_unchecked(security_id, ratio_numerator,
                                               ratio_denominator)

    # ------------------------------------------------------------------
    # Reference helpers
    # ------------------------------------------------------------------
    def has_acquisition_reference(self, reference_id: str) -> bool:
        with self._lock:
            return reference_id in self._acq_refs or reference_id in self._bonus_refs

    def has_disposal_reference(self, reference_id: str) -> bool:
        with self._lock:
            return reference_id in self._disp_refs

    def has_corporate_action(self, action_id: str) -> bool:
        with self._lock:
            return action_id in self._applied_ca_actions or action_id in self._demerger_refs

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

    def get_disposals(self) -> List[Disposal]:
        """Return a chronological copy of the immutable disposal history."""
        with self._lock:
            return sorted(
                list(self._disposals),
                key=lambda item: (item.disposal_date, item.disposal_id.hex),
            )

    def disposals_in_current_basis(self, security_id: UUID) -> List[Dict[str, Any]]:
        """Audit view: each historical disposal reconciled into current share units.

        Historical Disposal records are NOT modified.
        """
        out: List[Dict[str, Any]] = []
        for d in self.get_disposals_for_security(security_id):
            lot = self._lots.get(d.lot_id)
            if lot is None:
                continue
            out.append({
                "disposal_id": d.disposal_id,
                "lot_id": d.lot_id,
                "disposal_date": d.disposal_date,
                "quantity_as_recorded": d.quantity,
                "split_factor_at_disposal": d.split_factor_at_disposal,
                "current_split_factor": lot.split_factor,
                "quantity_in_current_basis": d.quantity_in_basis(lot.split_factor),
            })
        return out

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

    # ------------------------------------------------------------------
    # Integrity
    # ------------------------------------------------------------------
    def validate_fifo_integrity(self) -> List[str]:
        """Validate FIFO ordering and per-disposal share-basis reconciliation."""
        errors: List[str] = []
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

        disposals_by_lot: Dict[UUID, List[Disposal]] = {}
        for d in self._disposals:
            disposals_by_lot.setdefault(d.lot_id, []).append(d)

        for lot in self._lots.values():
            disposed_current = Decimal('0')
            for d in disposals_by_lot.get(lot.lot_id, []):
                disposed_current += d.quantity_in_basis(lot.split_factor)
            expected_remaining = lot.quantity - disposed_current
            if abs(lot.remaining_quantity - expected_remaining) > Decimal('0.0001'):
                errors.append(
                    f"Lot {lot.lot_id}: Remaining quantity mismatch. "
                    f"Expected {expected_remaining}, got {lot.remaining_quantity}")

            if lot.total_acquisition_cost != lot.disposed_cost_basis + lot.total_cost_basis:
                errors.append(f"Lot {lot.lot_id}: Monetary cost-basis invariant violated")

        return errors
