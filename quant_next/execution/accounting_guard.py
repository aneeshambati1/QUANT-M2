"""Ledger-boundary accounting idempotency guard for cash operations.

Batch 2A / D5: cash_ledger.py is protected and cannot be edited. Its public
methods already accept and persist ``reference_id`` on every recorded
transaction. This guard makes each cash accounting leg idempotent at the
ledger-operation boundary:

- A repeated namespaced reference '<fill_id>:<leg_type>' with an identical
  payload returns the ORIGINAL recorded transaction without re-applying.
- A repeated reference with a different payload raises an integrity error.
- Check-and-write is atomic under a lock SHARED BY ALL GUARD INSTANCES
  wrapping the same CashLedger (per-ledger lock registry keyed by ledger
  identity). Two guards over one ledger cannot race scan-then-write.

The fundamental duplicate protection is the persisted reference on the
ledger transaction itself; the index is rebuilt lazily from ledger history
so protection survives guard re-creation. Durable crash recovery is NOT
provided (Batch 2C). The registry holds weak references so ledgers are not
kept alive by their locks.
"""

from datetime import date
from decimal import Decimal
from typing import Callable, Dict, Tuple
from uuid import UUID
import threading
import weakref
import logging

from quant_next.accounting.cash_ledger import (
    CashLedger, CashTransaction, CashTransactionType
)
from quant_next.core.exceptions import ExecutionError

logger = logging.getLogger(__name__)

# Shared per-ledger locks: every guard instance wrapping the same ledger
# acquires the SAME RLock, making check-and-write atomic across instances.
_LEDGER_LOCKS: "weakref.WeakKeyDictionary[CashLedger, threading.RLock]" = (
    weakref.WeakKeyDictionary()
)
_REGISTRY_LOCK = threading.Lock()


def _lock_for_ledger(ledger: CashLedger) -> threading.RLock:
    """Return the shared lock for a ledger, creating it once atomically."""
    with _REGISTRY_LOCK:
        lock = _LEDGER_LOCKS.get(ledger)
        if lock is None:
            lock = threading.RLock()
            _LEDGER_LOCKS[ledger] = lock
        return lock


class AccountingReferenceConflictError(ExecutionError):
    """A stable accounting reference was resubmitted with a different payload."""


class CashAccountingGuard:
    """Idempotent wrapper around CashLedger fill-accounting operations."""

    def __init__(self, cash_ledger: CashLedger):
        self._cash = cash_ledger
        # SHARED lock: all guards over this ledger serialize check-and-write.
        self._lock = _lock_for_ledger(cash_ledger)
        self._refs: Dict[str, Tuple[Tuple, CashTransaction]] = {}
        self._indexed_count = 0

    def _index_existing(self) -> None:
        # Called under the shared lock. Incremental scan of ledger history:
        # picks up transactions recorded by ANY guard (or direct calls with
        # namespaced references) since the last scan.
        txns = self._cash.get_transactions()
        for txn in txns[self._indexed_count:]:
            if txn.reference_id and ":" in txn.reference_id:
                payload = (txn.transaction_type, txn.amount,
                           txn.transaction_date, txn.settlement_date)
                self._refs.setdefault(txn.reference_id, (payload, txn))
        self._indexed_count = len(txns)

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
            self._indexed_count = len(self._cash.get_transactions())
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
