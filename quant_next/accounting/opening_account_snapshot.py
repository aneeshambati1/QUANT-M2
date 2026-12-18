"""Immutable, checksummed opening-account snapshots for paper-account recovery.

An opening snapshot is restored into fresh accounting ledgers BEFORE the
execution event journal is opened and its fills replayed. This prevents
externally held lots/cash from being silently treated as zero or counted twice.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID

from quant_next.accounting.cash_ledger import (
    CashLedger, CashTransaction, CashTransactionType,
)
from quant_next.accounting.loss_pools import LossPoolEntry, LossPoolManager
from quant_next.accounting.tax_lots import (
    Disposal, HoldingPeriod, TaxLot, TaxLotLedger,
)


class OpeningAccountSnapshotError(ValueError):
    """Raised when opening-account evidence is missing or inconsistent."""


def _date(value: Any, label: str) -> date:
    if not isinstance(value, str):
        raise OpeningAccountSnapshotError(f"{label} must be an ISO date string")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise OpeningAccountSnapshotError(f"{label} must be an ISO date string") from exc


def _decimal(value: Any, label: str) -> Decimal:
    if not isinstance(value, str):
        raise OpeningAccountSnapshotError(f"{label} must be a decimal string")
    try:
        parsed = Decimal(value)
    except Exception as exc:
        raise OpeningAccountSnapshotError(f"{label} is not a decimal") from exc
    if not parsed.is_finite():
        raise OpeningAccountSnapshotError(f"{label} must be finite")
    return parsed


def _uuid(value: Any, label: str) -> UUID:
    if not isinstance(value, str):
        raise OpeningAccountSnapshotError(f"{label} must be a UUID string")
    try:
        return UUID(value)
    except ValueError as exc:
        raise OpeningAccountSnapshotError(f"{label} must be a UUID string") from exc


def _hash(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise OpeningAccountSnapshotError(f"{label} must be a SHA-256 digest")
    try:
        int(value, 16)
    except ValueError as exc:
        raise OpeningAccountSnapshotError(f"{label} must be a SHA-256 digest") from exc
    return value.lower()


def _holding_period(value: Any, label: str) -> HoldingPeriod:
    if not isinstance(value, str):
        raise OpeningAccountSnapshotError(f"{label} must be a holding-period string")
    try:
        return HoldingPeriod(value)
    except ValueError as exc:
        raise OpeningAccountSnapshotError(f"{label} is unsupported") from exc


def _canonical(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def _cash_transaction_to_dict(item: CashTransaction) -> dict[str, Any]:
    return {
        "transaction_id": str(item.transaction_id),
        "transaction_type": item.transaction_type.value,
        "amount": str(item.amount),
        "transaction_date": item.transaction_date.isoformat(),
        "settlement_date": item.settlement_date.isoformat(),
        "description": item.description,
        "reference_id": item.reference_id,
        "running_balance": str(item.running_balance),
    }


def _tax_lot_to_dict(item: TaxLot) -> dict[str, Any]:
    return {
        "lot_id": str(item.lot_id),
        "security_id": str(item.security_id),
        "acquisition_date": item.acquisition_date.isoformat(),
        "acquisition_price": str(item.acquisition_price),
        "quantity": str(item.quantity),
        "remaining_quantity": str(item.remaining_quantity),
        "acquisition_costs": str(item.acquisition_costs),
        "stt_paid_on_acquisition": item.stt_paid_on_acquisition,
        "fifo_rank": item.fifo_rank,
        "reference_id": item.reference_id,
        "disposed_cost_basis": str(item.disposed_cost_basis),
        "split_factor": str(item.split_factor),
        "is_bonus": item.is_bonus,
    }


def _disposal_to_dict(item: Disposal) -> dict[str, Any]:
    return {
        "disposal_id": str(item.disposal_id),
        "lot_id": str(item.lot_id),
        "disposal_date": item.disposal_date.isoformat(),
        "quantity": str(item.quantity),
        "proceeds_per_unit": str(item.proceeds_per_unit),
        "disposal_costs": str(item.disposal_costs),
        "realized_gain_loss": str(item.realized_gain_loss),
        "holding_period": item.holding_period.value,
        "reference_id": item.reference_id,
        "split_factor_at_disposal": str(item.split_factor_at_disposal),
    }


def _loss_pool_to_dict(item: LossPoolEntry) -> dict[str, Any]:
    return {
        "entry_id": str(item.entry_id),
        "originating_year": item.originating_year,
        "loss_character": item.loss_character.value,
        "original_amount": str(item.original_amount),
        "utilized_amount": str(item.utilized_amount),
        "expiry_year": item.expiry_year,
        "filing_eligible": item.filing_eligible,
        "source_disposal_ids": [str(value) for value in item.source_disposal_ids],
    }


def create_opening_account_snapshot(
    *,
    account_id: str,
    as_of: date,
    source_id: str,
    source_sha256: str,
    source_grade: str,
    reconciliation_reference: str,
    reconciled_by: str,
    reconciled_at: datetime,
    cash_ledger: CashLedger,
    tax_lot_ledger: TaxLotLedger,
    loss_pool_manager: LossPoolManager,
    marks: Mapping[UUID, Decimal],
) -> dict[str, Any]:
    """Export complete accounting opening state and per-instrument valuation marks.

    The caller must first reconcile the three ledgers to broker/bank evidence.
    This function serializes their exact state; it does not certify that the
    source statement is complete or legally authoritative.
    """
    if not isinstance(account_id, str) or not account_id.strip():
        raise ValueError("account_id is required")
    if type(as_of) is not date:
        raise TypeError("as_of must be a datetime.date")
    if not isinstance(source_id, str) or not source_id.strip():
        raise ValueError("source_id is required")
    source_sha256 = _hash(source_sha256, "source_sha256")
    if source_grade != "BROKER_RECONCILED":
        raise OpeningAccountSnapshotError(
            "opening account state requires BROKER_RECONCILED source evidence"
        )
    if not isinstance(reconciliation_reference, str) or not reconciliation_reference.strip():
        raise OpeningAccountSnapshotError("reconciliation_reference is required")
    if not isinstance(reconciled_by, str) or not reconciled_by.strip():
        raise OpeningAccountSnapshotError("reconciled_by is required")
    if (
        not isinstance(reconciled_at, datetime)
        or reconciled_at.tzinfo is None
        or reconciled_at.utcoffset() is None
    ):
        raise OpeningAccountSnapshotError("reconciled_at must be timezone-aware")
    if reconciled_at.date() < as_of:
        raise OpeningAccountSnapshotError("reconciliation cannot precede the opening snapshot date")
    if not isinstance(cash_ledger, CashLedger):
        raise TypeError("cash_ledger must be a CashLedger")
    if not isinstance(tax_lot_ledger, TaxLotLedger):
        raise TypeError("tax_lot_ledger must be a TaxLotLedger")
    if not isinstance(loss_pool_manager, LossPoolManager):
        raise TypeError("loss_pool_manager must be a LossPoolManager")
    if not isinstance(marks, Mapping) or any(not isinstance(k, UUID) for k in marks):
        raise TypeError("marks must be a mapping keyed by instrument UUID")
    for key, value in marks.items():
        if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
            raise ValueError(f"opening NAV mark for {key} must be a positive finite Decimal")

    cash_errors = cash_ledger.validate_invariants()
    lot_errors = tax_lot_ledger.validate_fifo_integrity()
    pool_errors = loss_pool_manager.validate_integrity()
    if cash_errors or lot_errors or pool_errors:
        raise OpeningAccountSnapshotError(
            "cannot snapshot unreconciled ledgers: "
            + "; ".join((cash_errors + lot_errors + pool_errors)[:12])
        )

    if any(item.transaction_date > as_of for item in cash_ledger.get_transactions()):
        raise OpeningAccountSnapshotError("cash ledger contains transactions after the snapshot cutoff")
    if any(item.effective_date > as_of for item in cash_ledger.get_restriction_events()):
        raise OpeningAccountSnapshotError("cash ledger contains future restriction events")
    if any(item.acquisition_date > as_of for item in tax_lot_ledger._acquisition_history):
        raise OpeningAccountSnapshotError("tax lot history contains acquisitions after the snapshot cutoff")
    if any(item.disposal_date > as_of for item in tax_lot_ledger._disposals):
        raise OpeningAccountSnapshotError("tax lot history contains disposals after the snapshot cutoff")
    cash_position = cash_ledger.get_position(as_of)
    # NAV cash is settled + receivables - payables; restrictions reduce buying
    # power, not shareholder net worth.
    current_cash = (
        cash_position.settled_cash
        + cash_position.unsettled_receivables
        - cash_position.unsettled_payables
    )
    current_positions: dict[UUID, Decimal] = {}
    for lot in tax_lot_ledger._lots.values():
        if lot.remaining_quantity > 0:
            current_positions[lot.security_id] = (
                current_positions.get(lot.security_id, Decimal("0"))
                + lot.remaining_quantity
            )
    if set(current_positions) - set(marks):
        raise OpeningAccountSnapshotError(
            "opening snapshot is missing marks for held instruments: "
            + ", ".join(sorted(str(value) for value in set(current_positions) - set(marks)))
        )
    opening_nav = current_cash + sum(
        (quantity * marks[security_id] for security_id, quantity in current_positions.items()),
        Decimal("0"),
    )

    payload: dict[str, Any] = {
        "schema_version": 1,
        "account_id": account_id,
        "as_of": as_of.isoformat(),
        "source": {
            "source_id": source_id,
            "source_sha256": source_sha256,
            "source_grade": source_grade,
            "reconciliation_reference": reconciliation_reference,
            "reconciled_by": reconciled_by,
            "reconciled_at": reconciled_at.isoformat(),
        },
        "cash": {
            "as_of": as_of.isoformat(),
            "transactions": [_cash_transaction_to_dict(item) for item in cash_ledger.get_transactions()],
            "restriction_events": [
                {
                    "effective_date": item.effective_date.isoformat(),
                    "restricted_cash": str(item.restricted_cash),
                    "reference_id": item.reference_id,
                }
                for item in cash_ledger.get_restriction_events()
            ],
        },
        "tax_lots": {
            "lots": [_tax_lot_to_dict(item) for item in sorted(tax_lot_ledger._lots.values(), key=lambda x: x.lot_id.hex)],
            "acquisition_history": [
                _tax_lot_to_dict(item) for item in tax_lot_ledger._acquisition_history
            ],
            "disposals": [_disposal_to_dict(item) for item in tax_lot_ledger._disposals],
            "applied_corporate_actions": tax_lot_ledger.applied_corporate_actions(),
            "bonus_action_references": tax_lot_ledger.bonus_action_references(),
            "demerger_action_references": tax_lot_ledger.demerger_action_references(),
        },
        "loss_pools": [
            _loss_pool_to_dict(item)
            for item in sorted(loss_pool_manager._pools.values(), key=lambda x: x.entry_id.hex)
        ],
        "marks": [
            {"instrument_id": str(key), "price": str(value)}
            for key, value in sorted(marks.items(), key=lambda item: item[0].hex)
        ],
        "opening_cash": str(current_cash),
        "opening_nav": str(opening_nav),
    }
    payload["snapshot_sha256"] = hashlib.sha256(_canonical(payload)).hexdigest()
    return payload


class OpeningAccountSnapshot:
    """Verified immutable account snapshot that restores before event replay."""

    def __init__(self, payload: Mapping[str, Any]):
        if not isinstance(payload, Mapping):
            raise TypeError("opening snapshot must be a JSON object")
        copied = json.loads(json.dumps(payload, sort_keys=True))
        digest = copied.pop("snapshot_sha256", None)
        expected = _hash(digest, "snapshot_sha256")
        actual = hashlib.sha256(_canonical(copied)).hexdigest()
        if actual != expected:
            raise OpeningAccountSnapshotError("opening account snapshot checksum mismatch")
        if copied.get("schema_version") != 1:
            raise OpeningAccountSnapshotError("unsupported opening snapshot schema_version")
        if not isinstance(copied.get("account_id"), str) or not copied["account_id"].strip():
            raise OpeningAccountSnapshotError("opening snapshot account_id is required")
        self.payload = copied
        self.snapshot_sha256 = expected
        self.account_id = copied["account_id"]
        self.as_of = _date(copied.get("as_of"), "as_of")
        self.source = copied.get("source", {})
        if not isinstance(self.source, dict):
            raise OpeningAccountSnapshotError("source must be an object")
        if not isinstance(self.source.get("source_id"), str) or not self.source["source_id"].strip():
            raise OpeningAccountSnapshotError("source.source_id is required")
        _hash(self.source.get("source_sha256"), "source.source_sha256")
        if self.source.get("source_grade") != "BROKER_RECONCILED":
            raise OpeningAccountSnapshotError("opening snapshot requires BROKER_RECONCILED source evidence")
        if not isinstance(self.source.get("reconciliation_reference"), str) or not self.source["reconciliation_reference"].strip():
            raise OpeningAccountSnapshotError("opening snapshot reconciliation_reference is required")
        if not isinstance(self.source.get("reconciled_by"), str) or not self.source["reconciled_by"].strip():
            raise OpeningAccountSnapshotError("opening snapshot reconciled_by is required")
        try:
            reconciled_at = datetime.fromisoformat(self.source.get("reconciled_at", "").replace("Z", "+00:00"))
        except (AttributeError, ValueError) as exc:
            raise OpeningAccountSnapshotError("opening snapshot reconciled_at must be ISO-8601") from exc
        if reconciled_at.tzinfo is None or reconciled_at.utcoffset() is None or reconciled_at.date() < self.as_of:
            raise OpeningAccountSnapshotError("opening snapshot reconciliation timestamp is invalid")
        self.opening_cash = _decimal(copied.get("opening_cash"), "opening_cash")
        self.opening_nav = _decimal(copied.get("opening_nav"), "opening_nav")
        self.marks: dict[UUID, Decimal] = {}
        for row in self._list("marks", copied.get("marks")):
            instrument = _uuid(row.get("instrument_id"), "marks.instrument_id")
            price = _decimal(row.get("price"), "marks.price")
            if price <= 0 or instrument in self.marks:
                raise OpeningAccountSnapshotError("opening marks must be positive and unique")
            self.marks[instrument] = price

    @staticmethod
    def _list(label: str, value: Any) -> list:
        if not isinstance(value, list):
            raise OpeningAccountSnapshotError(f"{label} must be an array")
        if any(not isinstance(item, dict) for item in value):
            raise OpeningAccountSnapshotError(f"{label} entries must be objects")
        return value

    @staticmethod
    def _parse_lot(item: Mapping[str, Any]) -> TaxLot:
        return TaxLot(
            lot_id=_uuid(item.get("lot_id"), "tax_lot.lot_id"),
            security_id=_uuid(item.get("security_id"), "tax_lot.security_id"),
            acquisition_date=_date(item.get("acquisition_date"), "tax_lot.acquisition_date"),
            acquisition_price=_decimal(item.get("acquisition_price"), "tax_lot.acquisition_price"),
            quantity=_decimal(item.get("quantity"), "tax_lot.quantity"),
            remaining_quantity=_decimal(item.get("remaining_quantity"), "tax_lot.remaining_quantity"),
            acquisition_costs=_decimal(item.get("acquisition_costs"), "tax_lot.acquisition_costs"),
            stt_paid_on_acquisition=item.get("stt_paid_on_acquisition"),
            fifo_rank=item.get("fifo_rank"),
            reference_id=item.get("reference_id"),
            disposed_cost_basis=_decimal(item.get("disposed_cost_basis"), "tax_lot.disposed_cost_basis"),
            split_factor=_decimal(item.get("split_factor"), "tax_lot.split_factor"),
            is_bonus=item.get("is_bonus"),
        )

    @staticmethod
    def _parse_disposal(item: Mapping[str, Any]) -> Disposal:
        return Disposal(
            disposal_id=_uuid(item.get("disposal_id"), "disposal.disposal_id"),
            lot_id=_uuid(item.get("lot_id"), "disposal.lot_id"),
            disposal_date=_date(item.get("disposal_date"), "disposal.disposal_date"),
            quantity=_decimal(item.get("quantity"), "disposal.quantity"),
            proceeds_per_unit=_decimal(item.get("proceeds_per_unit"), "disposal.proceeds_per_unit"),
            disposal_costs=_decimal(item.get("disposal_costs"), "disposal.disposal_costs"),
            realized_gain_loss=_decimal(item.get("realized_gain_loss"), "disposal.realized_gain_loss"),
            holding_period=_holding_period(item.get("holding_period"), "disposal.holding_period"),
            reference_id=item.get("reference_id"),
            split_factor_at_disposal=_decimal(
                item.get("split_factor_at_disposal"), "disposal.split_factor_at_disposal"
            ),
        )

    @classmethod
    def from_file(cls, path: str | Path) -> "OpeningAccountSnapshot":
        snapshot_path = Path(path)
        try:
            payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OpeningAccountSnapshotError(f"cannot read opening account snapshot: {exc}") from exc
        return cls(payload)

    def write(self, path: str | Path) -> str:
        """Atomically write sensitive account history with owner-only permissions."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = dict(self.payload)
        encoded["snapshot_sha256"] = self.snapshot_sha256
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=str(target.parent),
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                os.chmod(temp_path, 0o600)
                json.dump(
                    encoded,
                    handle,
                    sort_keys=True,
                    indent=2,
                    ensure_ascii=False,
                    allow_nan=False,
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
            try:
                os.chmod(target, 0o600)
                directory_fd = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                # Some filesystems do not support directory fsync/chmod. The
                # file itself was created mode 0600 before the atomic replace.
                pass
        except Exception:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        return self.snapshot_sha256

    def restore(
        self,
        *,
        cash_ledger: CashLedger,
        tax_lot_ledger: TaxLotLedger,
        loss_pool_manager: LossPoolManager,
    ) -> None:
        """Restore fresh ledgers. Must run before EventStore/FillProcessor replay."""
        if cash_ledger.get_transactions() or tax_lot_ledger._lots or loss_pool_manager._pools:
            raise OpeningAccountSnapshotError("opening snapshot can only restore empty ledgers")
        cash = self.payload.get("cash")
        if not isinstance(cash, dict) or _date(cash.get("as_of"), "cash.as_of") != self.as_of:
            raise OpeningAccountSnapshotError("cash snapshot date does not match account snapshot")
        cash_ledger.set_as_of(self.as_of)
        previous = Decimal("0")
        seen_txn: set[UUID] = set()
        for raw in self._list("cash.transactions", cash.get("transactions")):
            txn_id = _uuid(raw.get("transaction_id"), "cash.transaction_id")
            if txn_id in seen_txn:
                raise OpeningAccountSnapshotError("duplicate cash transaction IDs")
            seen_txn.add(txn_id)
            try:
                txn_type = CashTransactionType(raw.get("transaction_type"))
            except ValueError as exc:
                raise OpeningAccountSnapshotError("unsupported cash transaction type") from exc
            transaction_date = _date(raw.get("transaction_date"), "cash.transaction_date")
            settlement_date = _date(raw.get("settlement_date"), "cash.settlement_date")
            if transaction_date > self.as_of:
                raise OpeningAccountSnapshotError(
                    "cash transaction occurs after the opening snapshot cutoff"
                )
            if settlement_date < transaction_date:
                raise OpeningAccountSnapshotError(
                    "cash settlement date cannot precede transaction date"
                )
            txn = CashTransaction(
                transaction_id=txn_id,
                transaction_type=txn_type,
                amount=_decimal(raw.get("amount"), "cash.amount"),
                transaction_date=transaction_date,
                settlement_date=settlement_date,
                description=raw.get("description"),
                reference_id=raw.get("reference_id"),
                running_balance=_decimal(raw.get("running_balance"), "cash.running_balance"),
            )
            restored = cash_ledger._record_transaction(txn)
            previous += txn.amount
            if restored.running_balance != previous or txn.running_balance != previous:
                raise OpeningAccountSnapshotError("cash running-balance history is inconsistent")
        restrictions = self._list("cash.restriction_events", cash.get("restriction_events"))
        for raw in restrictions:
            effective_date = _date(
                raw.get("effective_date"), "cash.restriction.effective_date"
            )
            if effective_date > self.as_of:
                raise OpeningAccountSnapshotError(
                    "cash restriction event occurs after the opening snapshot cutoff"
                )
            cash_ledger.set_restricted_cash(
                _decimal(raw.get("restricted_cash"), "cash.restricted_cash"),
                effective_date,
                raw.get("reference_id"),
            )

        lot_state = self.payload.get("tax_lots")
        if not isinstance(lot_state, dict):
            raise OpeningAccountSnapshotError("tax_lots must be an object")
        lots = [self._parse_lot(item) for item in self._list("tax_lots.lots", lot_state.get("lots"))]
        history = [
            self._parse_lot(item)
            for item in self._list("tax_lots.acquisition_history", lot_state.get("acquisition_history"))
        ]
        disposals = [
            self._parse_disposal(item)
            for item in self._list("tax_lots.disposals", lot_state.get("disposals"))
        ]
        if any(lot.acquisition_date > self.as_of for lot in lots + history):
            raise OpeningAccountSnapshotError(
                "tax-lot acquisition occurs after the opening snapshot cutoff"
            )
        if any(item.disposal_date > self.as_of for item in disposals):
            raise OpeningAccountSnapshotError(
                "tax-lot disposal occurs after the opening snapshot cutoff"
            )
        lot_map = {lot.lot_id: lot for lot in lots}
        if len(lot_map) != len(lots):
            raise OpeningAccountSnapshotError("duplicate tax lot IDs")
        history_ids = [lot.lot_id for lot in history]
        if len(set(history_ids)) != len(history_ids):
            raise OpeningAccountSnapshotError("duplicate acquisition-history lot IDs")
        if set(history_ids) != set(lot_map):
            raise OpeningAccountSnapshotError(
                "acquisition history must cover every tax lot exactly once"
            )
        if any(item.lot_id not in lot_map for item in disposals):
            raise OpeningAccountSnapshotError("disposal references a tax lot missing from snapshot")
        if len({item.disposal_id for item in disposals}) != len(disposals):
            raise OpeningAccountSnapshotError("duplicate disposal IDs")
        tax_lot_ledger._lots = lot_map
        tax_lot_ledger._acquisition_history = history
        tax_lot_ledger._disposals = disposals
        counters: dict[UUID, int] = {}
        for lot in lots:
            counters[lot.security_id] = max(counters.get(lot.security_id, 0), lot.fifo_rank)
        tax_lot_ledger._fifo_counters = counters

        for lot in history:
            if lot.reference_id is None:
                continue
            payload = (
                lot.security_id, lot.acquisition_date, lot.acquisition_price,
                lot.quantity, lot.acquisition_costs, lot.stt_paid_on_acquisition,
            )
            if lot.reference_id in tax_lot_ledger._acq_refs:
                raise OpeningAccountSnapshotError("duplicate acquisition reference IDs")
            tax_lot_ledger._acq_refs[lot.reference_id] = (payload, lot.lot_id)

        disposal_groups: dict[str, list[Disposal]] = {}
        for item in disposals:
            if item.reference_id is not None:
                disposal_groups.setdefault(item.reference_id, []).append(item)
        for reference_id, group in disposal_groups.items():
            lots_for_disposal = [lot_map[item.lot_id] for item in group]
            security_ids = {lot.security_id for lot in lots_for_disposal}
            dates = {item.disposal_date for item in group}
            proceeds = {item.proceeds_per_unit for item in group}
            if len(security_ids) != 1 or len(dates) != 1 or len(proceeds) != 1:
                raise OpeningAccountSnapshotError(
                    "historical disposal group has inconsistent replay identity"
                )
            payload = (
                next(iter(security_ids)),
                next(iter(dates)),
                sum((item.quantity for item in group), Decimal("0")),
                next(iter(proceeds)),
                sum((item.disposal_costs for item in group), Decimal("0")),
            )
            tax_lot_ledger._disp_refs[reference_id] = (payload, [item.disposal_id for item in group])

        tax_lot_ledger.restore_applied_corporate_actions(
            lot_state.get("applied_corporate_actions", {})
        )
        tax_lot_ledger.restore_bonus_action_references(
            lot_state.get("bonus_action_references", {})
        )
        tax_lot_ledger.restore_demerger_action_references(
            lot_state.get("demerger_action_references", {})
        )
        tax_lot_ledger.acknowledge_durable_dedup()
        lot_errors = tax_lot_ledger.validate_fifo_integrity()
        if lot_errors:
            raise OpeningAccountSnapshotError(
                "restored tax lot ledger is inconsistent: " + "; ".join(lot_errors[:10])
            )

        loss_entries = self._list("loss_pools", self.payload.get("loss_pools"))
        for raw in loss_entries:
            entry = LossPoolEntry(
                entry_id=_uuid(raw.get("entry_id"), "loss_pool.entry_id"),
                originating_year=raw.get("originating_year"),
                loss_character=_holding_period(raw.get("loss_character"), "loss_pool.loss_character"),
                original_amount=_decimal(raw.get("original_amount"), "loss_pool.original_amount"),
                utilized_amount=_decimal(raw.get("utilized_amount"), "loss_pool.utilized_amount"),
                expiry_year=raw.get("expiry_year"),
                filing_eligible=raw.get("filing_eligible"),
                source_disposal_ids=tuple(
                    _uuid(value, "loss_pool.source_disposal_ids")
                    for value in raw.get("source_disposal_ids", [])
                ),
            )
            if entry.entry_id in loss_pool_manager._pools:
                raise OpeningAccountSnapshotError("duplicate loss pool entry IDs")
            if any(value not in {item.disposal_id for item in disposals} for value in entry.source_disposal_ids):
                raise OpeningAccountSnapshotError("loss pool references missing disposal IDs")
            loss_pool_manager._pools[entry.entry_id] = entry
            loss_pool_manager._by_year.setdefault(entry.originating_year, []).append(entry.entry_id)
            loss_pool_manager._by_character[entry.loss_character].append(entry.entry_id)

        restored_cash_position = cash_ledger.get_position(self.as_of)
        restored_cash = (
            restored_cash_position.settled_cash
            + restored_cash_position.unsettled_receivables
            - restored_cash_position.unsettled_payables
        )
        if restored_cash != self.opening_cash:
            raise OpeningAccountSnapshotError("restored cash does not match opening_cash")
        held: dict[UUID, Decimal] = {}
        for lot in lots:
            if lot.remaining_quantity > 0:
                held[lot.security_id] = held.get(lot.security_id, Decimal("0")) + lot.remaining_quantity
        if set(held) - set(self.marks):
            raise OpeningAccountSnapshotError("opening marks do not cover every held security")
        restored_position = cash_ledger.get_position(self.as_of)
        restored_net_cash = (
            restored_position.settled_cash
            + restored_position.unsettled_receivables
            - restored_position.unsettled_payables
        )
        nav = restored_net_cash + sum(
            (quantity * self.marks[security] for security, quantity in held.items()),
            Decimal("0"),
        )
        if nav != self.opening_nav:
            raise OpeningAccountSnapshotError("restored account NAV does not match opening snapshot")
        if loss_pool_manager.validate_integrity():
            raise OpeningAccountSnapshotError("restored loss pools failed integrity validation")
