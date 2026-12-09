"""Fill processing with accounting integration.

Batch 2A corrections:
- D4: trade-date (broker-note) acquisition/disposal dates; gross proceeds
  and disposal costs recorded separately; configurable historical
  settlement approximation (T+2 before 2023-01-27, T+1 after; weekend
  skipping only). Per-security phased T+1 batches, exchange holidays and
  T+0 are NOT modelled (Batch 2B).
- D5: every accounting leg carries a stable namespaced reference
  '<fill_id>:<leg_type>' enforced at the ledger boundary (cash via
  CashAccountingGuard; tax lots natively). Processor markers only
  optimize retries. Sell fills pre-validate position BEFORE any cash
  write. Registered as a CRITICAL handler.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional, Callable, Set, Tuple, List, Dict
from uuid import UUID
import logging

from quant_next.execution.events import (
    EventType, FillReceivedEvent, OrderSide, OrderState
)
from quant_next.execution.event_store import EventStore
from quant_next.execution.accounting_guard import (
    CashAccountingGuard, AccountingReferenceConflictError
)
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.core.exceptions import ExecutionError, InsufficientFundsError

logger = logging.getLogger(__name__)

# Historical settlement approximation boundary (NSE press release 27-Jan-2023:
# complete market transition to T+1). Phased per-security batches between
# 25-Feb-2022 and 26-Jan-2023 are approximated as T+2 (documented limitation).
T_PLUS_1_START = date(2023, 1, 27)


class FillProcessor:
    """Process fills and update accounting ledgers.
    
    Key invariants:
    - Duplicate fills never duplicate accounting entries (ledger-boundary
      references, not just in-memory markers)
    - Partial fills update all ledgers consistently
    - Pending sells don't reduce exposure until filled
    - All fees charged at fill event, not proportionally
    """
    
    def __init__(self, event_store: EventStore,
                tax_lot_ledger: TaxLotLedger,
                cash_ledger: CashLedger,
                settlement_cycle: Optional[Callable[[date], int]] = None):
        self.event_store = event_store
        self.tax_lots = tax_lot_ledger
        self.cash = cash_ledger
        self._cash_guard = CashAccountingGuard(cash_ledger)
        # Configurable so Batch 2B can substitute a real exchange calendar.
        self._settlement_cycle = settlement_cycle or self._default_settlement_cycle
        
        self.event_store.register_handler(
            EventType.FILL_RECEIVED, self._on_fill_received, critical=True
        )
        
        self._processed_fills: Set[Tuple[UUID, UUID]] = set()
    
    @staticmethod
    def _default_settlement_cycle(trade_date: date) -> int:
        """T+2 before 27-Jan-2023, T+1 on/after (approximation, see module doc)."""
        return 2 if trade_date < T_PLUS_1_START else 1
    
    def _on_fill_received(self, event: object) -> None:
        """Handle fill received event (critical accounting handler)."""
        if not isinstance(event, FillReceivedEvent):
            return
        
        fill_key = (event.order_id, event.fill_id)
        if fill_key in self._processed_fills:
            logger.warning(f"Duplicate fill ignored: {event.fill_id}")
            return
        
        # Marker is an optimization only; ledger references are the real
        # protection. A crash between a ledger write and this marker is
        # safe: replay finds the reference and skips the completed leg.
        self._process_fill(event)
        self._processed_fills.add(fill_key)
    
    def _process_fill(self, event: FillReceivedEvent) -> None:
        """Process a single fill event."""
        order_state = self.event_store.get_order_state(event.order_id)
        if order_state is None:
            raise ExecutionError(f"Order {event.order_id} not found for fill")
        
        trade_date = event.timestamp.date()
        settlement_date = self._calculate_settlement_date(event.timestamp)
        notional = event.notional
        
        if order_state.side == OrderSide.BUY:
            self._process_buy_fill(event, order_state, trade_date,
                                   settlement_date, notional)
        else:
            self._process_sell_fill(event, order_state, trade_date,
                                    settlement_date, notional)
        
        logger.debug(
            f"Processed fill {event.fill_id}: {order_state.side.value} "
            f"{event.fill_quantity} @ {event.fill_price}"
        )
    
    def _process_buy_fill(self, event: FillReceivedEvent,
                         order_state: OrderState,
                         trade_date: date,
                         settlement_date: date,
                         notional: Decimal) -> None:
        """Process a buy fill with namespaced idempotent legs."""
        ref = self._cash_guard.leg_reference
        self._cash_guard.record_purchase(
            amount=notional,
            transaction_date=trade_date,
            settlement_date=settlement_date,
            description=f"Buy {event.fill_quantity} @ {event.fill_price}",
            reference_id=ref(event.fill_id, "purchase")
        )
        
        if event.fees > 0:
            self._cash_guard.record_fees(
                amount=event.fees,
                transaction_date=trade_date,
                description=f"Fees for fill {event.fill_id}",
                reference_id=ref(event.fill_id, "fees")
            )
        
        # D4: broker-note TRADE date, not settlement date.
        self.tax_lots.acquire(
            security_id=event.security_id,
            acquisition_date=trade_date,
            price=event.fill_price,
            quantity=event.fill_quantity,
            acquisition_costs=event.fees,
            stt_paid=True,
            reference_id=ref(event.fill_id, "acquire")
        )
    
    def _process_sell_fill(self, event: FillReceivedEvent,
                          order_state: OrderState,
                          trade_date: date,
                          settlement_date: date,
                          notional: Decimal) -> None:
        """Process a sell fill with namespaced idempotent legs.
        
        Pre-validates available position BEFORE any cash write so the
        dominant partial-failure mode (cash credited, disposal failed)
        cannot occur on first delivery. On replay after a corrected
        failure, already-committed legs are skipped by reference.
        """
        ref = self._cash_guard.leg_reference
        disp_ref = ref(event.fill_id, "dispose")
        
        already_disposed = disp_ref in self.tax_lots._disp_refs
        if not already_disposed:
            available = self.tax_lots.get_total_position(event.security_id)
            if available < event.fill_quantity:
                raise InsufficientFundsError(
                    f"Sell fill {event.fill_id}: insufficient position "
                    f"(have {available}, need {event.fill_quantity}); "
                    f"no accounting applied"
                )
        
        self._cash_guard.record_sale_proceeds(
            amount=notional,
            transaction_date=trade_date,
            settlement_date=settlement_date,
            description=f"Sell {event.fill_quantity} @ {event.fill_price}",
            reference_id=ref(event.fill_id, "sale")
        )
        
        if event.fees > 0:
            self._cash_guard.record_fees(
                amount=event.fees,
                transaction_date=trade_date,
                description=f"Fees for fill {event.fill_id}",
                reference_id=ref(event.fill_id, "fees")
            )
        
        # D4: GROSS proceeds per unit + explicit disposal costs; trade date.
        self.tax_lots.dispose(
            security_id=event.security_id,
            disposal_date=trade_date,
            quantity=event.fill_quantity,
            proceeds_per_unit=event.fill_price,
            disposal_costs=event.fees,
            reference_id=disp_ref
        )
    
    def _calculate_settlement_date(self, trade_timestamp: datetime) -> date:
        """Settlement date from trade timestamp using configured cycle.
        
        Approximation: weekend skipping only; exchange holidays are not
        modelled (Batch 2B). Cycle is T+2/T+1 by era unless overridden.
        """
        trade_date = trade_timestamp.date()
        lag = self._settlement_cycle(trade_date)
        settlement = trade_date
        added = 0
        while added < lag:
            settlement += timedelta(days=1)
            if settlement.weekday() < 5:
                added += 1
        return settlement
    
    def reconcile(self) -> List[str]:
        """Reconcile FILL_RECEIVED events against accounting references.
        
        Returns discrepancies (empty when fully reconciled). Every fill
        event must have its expected cash and tax-lot legs recorded
        exactly once under its namespaced references.
        """
        problems: List[str] = []
        txns = self.cash.get_transactions()
        ref_counts: Dict[str, int] = {}
        for t in txns:
            if t.reference_id:
                ref_counts[t.reference_id] = ref_counts.get(t.reference_id, 0) + 1
        for ref, count in ref_counts.items():
            if count > 1:
                problems.append(f"Cash reference {ref!r} recorded {count} times")
        
        for ev in self.event_store.get_all_events():
            if ev.event_type != EventType.FILL_RECEIVED:
                continue
            state = self.event_store.get_order_state(ev.order_id)
            fid = ev.fill_id
            if state is not None and state.side == OrderSide.BUY:
                if ref_counts.get(f"{fid}:purchase", 0) != 1:
                    problems.append(f"Fill {fid}: purchase leg missing/duplicated")
                if f"{fid}:acquire" not in self.tax_lots._acq_refs:
                    problems.append(f"Fill {fid}: acquire leg missing")
            else:
                if ref_counts.get(f"{fid}:sale", 0) != 1:
                    problems.append(f"Fill {fid}: sale leg missing/duplicated")
                if f"{fid}:dispose" not in self.tax_lots._disp_refs:
                    problems.append(f"Fill {fid}: dispose leg missing")
            if ev.fees > 0 and ref_counts.get(f"{fid}:fees", 0) != 1:
                problems.append(f"Fill {fid}: fees leg missing/duplicated")
        return problems
    
    def get_processed_fill_count(self) -> int:
        """Get number of fills processed."""
        return len(self._processed_fills)
    
    def is_fill_processed(self, order_id: UUID, fill_id: UUID) -> bool:
        """Check if a fill has been processed."""
        return (order_id, fill_id) in self._processed_fills
