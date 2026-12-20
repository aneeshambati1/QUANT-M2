"""Fill processing with accounting integration.

Batch 2A corrections:
- D4: trade-date (broker-note) acquisition/disposal dates; gross proceeds
  and disposal costs recorded separately; configurable historical
  settlement approximation (T+2 before 2023-01-27, T+1 after; weekend
  skipping only). Per-security phased T+1 batches, exchange holidays and
  T+0 are NOT modelled (Batch 2B).
- D5: every accounting leg carries a stable namespaced reference
  '<fill_id>:<leg_type>' enforced at the ledger boundary (cash via
  CashAccountingGuard with a shared per-ledger lock; tax lots natively).
  Processor markers only optimize retries. Sell fills pre-validate
  position BEFORE any cash write. Registered as a CRITICAL handler.
- Reconciliation validates recorded AMOUNTS and payloads against the
  fill event, not merely the existence of references.
- Optional SQLite-backed EventStore history is replayed on attachment so
  fresh cash/lot ledgers can be rebuilt from accepted fills.
- Optional TaxAwarePnLComputer projection consumes existing Disposal
  records; it never repeats the tax-lot disposal.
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
from quant_next.accounting.tax_aware_pnl import TaxAwarePnLComputer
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
                settlement_cycle: Optional[Callable[[date], int]] = None,
                tax_aware_pnl: Optional[TaxAwarePnLComputer] = None,
                symbol_resolver: Optional[Callable[[UUID], str]] = None):
        if tax_aware_pnl is not None and tax_aware_pnl.ledger is not tax_lot_ledger:
            raise ValueError("tax_aware_pnl must use the same TaxLotLedger as FillProcessor")
        if tax_aware_pnl is not None and symbol_resolver is None:
            raise ValueError("symbol_resolver is required when tax_aware_pnl is enabled")
        if tax_aware_pnl is None and symbol_resolver is not None:
            raise ValueError("symbol_resolver requires tax_aware_pnl")
        self.event_store = event_store
        self.tax_lots = tax_lot_ledger
        self.cash = cash_ledger
        self._cash_guard = CashAccountingGuard(cash_ledger)
        # Configurable so Batch 2B can substitute a real exchange calendar.
        self._settlement_cycle = settlement_cycle or self._default_settlement_cycle
        self.tax_aware_pnl = tax_aware_pnl
        self._symbol_resolver = symbol_resolver
        self._processed_fills: Set[Tuple[UUID, UUID]] = set()
        self.event_store.register_handler(
            EventType.FILL_RECEIVED, self._on_fill_received, critical=True
        )
        for stored_event in self.event_store.replay():
            if stored_event.event_type == EventType.FILL_RECEIVED:
                self._on_fill_received(stored_event)
    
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
        
        already_disposed = self.tax_lots.has_disposal_reference(disp_ref)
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
        disposals = self.tax_lots.dispose(
            security_id=event.security_id,
            disposal_date=trade_date,
            quantity=event.fill_quantity,
            proceeds_per_unit=event.fill_price,
            disposal_costs=event.fees,
            reference_id=disp_ref
        )
        if self.tax_aware_pnl is not None:
            symbol = self._symbol_resolver(event.security_id)
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError("symbol_resolver returned an invalid security symbol")
            self.tax_aware_pnl.record_accepted_disposals(
                symbol=symbol, trade_date=trade_date,
                quantity=event.fill_quantity, price_per_share=event.fill_price,
                disposals=disposals, reference_id=disp_ref,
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
        """Reconcile FILL_RECEIVED events against accounting records.
        
        Validates that every fill's expected legs exist EXACTLY ONCE and
        that recorded amounts, prices, quantities and dates match the
        fill event payload — not merely that references exist.
        Returns discrepancies (empty when fully reconciled).
        """
        problems: List[str] = []
        txns = self.cash.get_transactions()
        by_ref: Dict[str, list] = {}
        for t in txns:
            if t.reference_id:
                by_ref.setdefault(t.reference_id, []).append(t)
        for ref, group in by_ref.items():
            if len(group) > 1:
                problems.append(f"Cash reference {ref!r} recorded {len(group)} times")
        
        for ev in self.event_store.get_all_events():
            if ev.event_type != EventType.FILL_RECEIVED:
                continue
            state = self.event_store.get_order_state(ev.order_id)
            fid = ev.fill_id
            trade_date = ev.timestamp.date()
            settle = self._calculate_settlement_date(ev.timestamp)
            notional = ev.notional

            # Fee schedule detail is carried by the immutable fill event even
            # though the cash ledger books one aggregate fee debit per fill.
            metadata = ev.metadata or {}
            breakdown = metadata.get("fee_breakdown")
            if breakdown is not None:
                try:
                    declared_total = Decimal(str(breakdown["total"]))
                    line_total = sum(
                        (Decimal(str(line["amount"])) for line in breakdown["lines"]),
                        Decimal("0"),
                    )
                    if declared_total != ev.fees:
                        problems.append(
                            f"Fill {fid}: fee breakdown total {declared_total} != event fees {ev.fees}"
                        )
                    if line_total != declared_total:
                        problems.append(
                            f"Fill {fid}: fee line sum {line_total} != breakdown total {declared_total}"
                        )
                    if metadata.get("fee_model") == "effective_dated_schedule":
                        for required_key in ("schedule_id", "schedule_grade", "exchange", "trade_date"):
                            if not breakdown.get(required_key):
                                problems.append(
                                    f"Fill {fid}: effective-dated fee breakdown missing {required_key}"
                                )
                        if breakdown.get("trade_date") != trade_date.isoformat():
                            problems.append(
                                f"Fill {fid}: fee schedule trade date "
                                f"{breakdown.get('trade_date')} != fill date {trade_date}"
                            )
                except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                    problems.append(f"Fill {fid}: malformed fee breakdown metadata ({exc})")

            def check_cash(ref: str, signed_amount: Decimal,
                           t_date: date, s_date: date, label: str) -> None:
                group = by_ref.get(ref, [])
                if len(group) != 1:
                    problems.append(
                        f"Fill {fid}: {label} leg missing/duplicated")
                    return
                t = group[0]
                if t.amount != signed_amount:
                    problems.append(
                        f"Fill {fid}: {label} amount {t.amount} != {signed_amount}")
                if t.transaction_date != t_date or t.settlement_date != s_date:
                    problems.append(
                        f"Fill {fid}: {label} dates do not match fill")
            
            if state is not None and state.side == OrderSide.BUY:
                check_cash(f"{fid}:purchase", -notional, trade_date, settle, "purchase")
                lot = self.tax_lots.get_lot_by_reference(f"{fid}:acquire")
                if lot is None:
                    problems.append(f"Fill {fid}: acquire leg missing")
                else:
                    if (lot.quantity != ev.fill_quantity
                            or lot.acquisition_price != ev.fill_price
                            or lot.acquisition_costs != ev.fees
                            or lot.acquisition_date != trade_date
                            or lot.security_id != ev.security_id):
                        problems.append(
                            f"Fill {fid}: acquire payload does not match fill")
            else:
                check_cash(f"{fid}:sale", notional, trade_date, settle, "sale")
                disposals = self.tax_lots.get_disposals_by_reference(f"{fid}:dispose")
                if not disposals:
                    problems.append(f"Fill {fid}: dispose leg missing")
                else:
                    total_qty = sum(d.quantity for d in disposals)
                    total_costs = sum(d.disposal_costs for d in disposals)
                    if total_qty != ev.fill_quantity:
                        problems.append(
                            f"Fill {fid}: disposed qty {total_qty} != {ev.fill_quantity}")
                    if total_costs != ev.fees:
                        problems.append(
                            f"Fill {fid}: disposal costs {total_costs} != {ev.fees}")
                    for d in disposals:
                        if (d.proceeds_per_unit != ev.fill_price
                                or d.disposal_date != trade_date):
                            problems.append(
                                f"Fill {fid}: disposal payload does not match fill")
            if ev.fees > 0:
                check_cash(f"{fid}:fees", -ev.fees, trade_date, trade_date, "fees")
        return problems
    
    def get_processed_fill_count(self) -> int:
        """Get number of fills processed."""
        return len(self._processed_fills)
    
    def is_fill_processed(self, order_id: UUID, fill_id: UUID) -> bool:
        """Check if a fill has been processed."""
        return (order_id, fill_id) in self._processed_fills
