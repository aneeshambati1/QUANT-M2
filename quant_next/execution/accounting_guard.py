"""Ledger-boundary accounting idempotency guard for cash operations.

Batch 2A / D5: cash_ledger.py is protected and cannot be edited. Its public
methods already accept and persist ``reference_id`` on every recorded
transaction. This guard uses that capability to make each cash accounting
leg idempotent at the ledger-operation boundary:

- A repeated namespaced reference '<fill_id>:<leg_type>' with an identical
  payload returns the ORIGINAL recorded transaction without re-applying.
- A repeated reference with a different payload raises an integrity error.
- Check-and-write is atomic under a lock (no scan-then-write race).

The fundamental duplicate protection is the persisted reference on the
ledger transaction itself, not processor-level in-memory markers. The
index is rebuilt lazily from ledger history, so protection survives guard
re-creation within the process. Durable crash recovery is NOT provided
(Batch 2C).
"""

from datetime import date
from decimal import Decimal
from typing import Callable, Dict, Tuple
from uuid import UUID
import threading
import logging

from quant_next.accounting.cash_ledger import (
    CashLedger, CashTransaction, CashTransactionType
)
from quant_next.core.exceptions import ExecutionError

logger = logging.getLogger(__name__)


class AccountingReferenceConflictError(ExecutionError):
    """A stable accounting reference was resubmitted with a different payload."""


class CashAccountingGuard:
    """Idempotent wrapper around CashLedger fill-accounting operations."""

    def __init__(self, cash_ledger: CashLedger):
        self._cash = cash_ledger
        self._lock = threading.RLock()
        self._refs: Dict[str, Tuple[Tuple, CashTransaction]] = {}
        self._indexed = False

    def _index_existing(self) -> None:
        if self._indexed:
            return
        for txn in self._cash.get_transactions():
            if txn.reference_id and ":" in txn.reference_id:
                payload = (txn.transaction_type, txn.amount,
                           txn.transaction_date, txn.settlement_date)
                self._refs.setdefault(txn.reference_id, (payload, txn))
        self._indexed = True

    def _apply(self, reference_id: str, payload: Tuple,
               operation: Callable[[], CashTransaction]) -> CashTransaction:
        with self._lock:
            self._index_existing()
            existing = self._refs.get(reference_id)
            if existing is not None:
                prev_payload, txn = existing
                if prev_payload != payload:
                    raise AccountingReferenceConflictError(
                        f"Accounting reference {reference_id!r} already "
                        f"recorded with a different payload"
                    )
                return txn
            txn = operation()
            if txn.reference_id != reference_id:
                raise ExecutionError(
                    f"Cash ledger did not persist reference {reference_id!r}"
                )
            self._refs[reference_id] = (payload, txn)
            return txn

    @staticmethod
    def leg_reference(fill_id: UUID, leg_type: str) -> str:
        """Stable namespaced accounting reference: '<fill_id>:<leg_type>'."""
        return f"{fill_id}:{leg_type}"

    def record_purchase(self, amount: Decimal, transaction_date: date,
                        settlement_date: date, description: str,
                        reference_id: str) -> CashTransaction:
        payload = (CashTransactionType.PURCHASE, -amount,
                   transaction_date, settlement_date)
        return self._apply(reference_id, payload, lambda: self._cash.record_purchase(
            amount=amount, transaction_date=transaction_date,
            settlement_date=settlement_date, description=description,
            reference_id=reference_id))

    def record_sale_proceeds(self, amount: Decimal, transaction_date: date,
                             settlement_date: date, description: str,
                             reference_id: str) -> CashTransaction:
        payload = (CashTransactionType.SALE_PROCEEDS, amount,
                   transaction_date, settlement_date)
        return self._apply(reference_id, payload, lambda: self._cash.record_sale_proceeds(
            amount=amount, transaction_date=transaction_date,
            settlement_date=settlement_date, description=description,
            reference_id=reference_id))

    def record_fees(self, amount: Decimal, transaction_date: date,
                    description: str, reference_id: str) -> CashTransaction:
        payload = (CashTransactionType.FEES, -amount,
                   transaction_date, transaction_date)
        return self._apply(reference_id, payload, lambda: self._cash.record_fees(
            amount=amount, transaction_date=transaction_date,
            description=description, reference_id=reference_id))
