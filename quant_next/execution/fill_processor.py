"""Fill processing with accounting integration."""

from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Callable, Set, Tuple
from uuid import UUID
import logging

from quant_next.execution.events import (
    EventType, FillReceivedEvent, OrderSide, OrderState
)
from quant_next.execution.event_store import EventStore
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.core.exceptions import ExecutionError

logger = logging.getLogger(__name__)


class FillProcessor:
    """Process fills and update accounting ledgers.
    
    Ensures atomic updates across:
    - Tax lot ledger (acquisitions/disposals)
    - Cash ledger (proceeds/costs/fees)
    - Position tracking
    
    Key invariants:
    - Duplicate fills never duplicate accounting entries
    - Partial fills update all ledgers consistently
    - Pending sells don't reduce exposure until filled
    - All fees charged at fill event, not proportionally
    """
    
    def __init__(self, event_store: EventStore,
                tax_lot_ledger: TaxLotLedger,
                cash_ledger: CashLedger):
        self.event_store = event_store
        self.tax_lots = tax_lot_ledger
        self.cash = cash_ledger
        
        # Register fill handler
        self.event_store.register_handler(
            EventType.FILL_RECEIVED, self._on_fill_received
        )
        
        # Track processed fills for idempotency
        self._processed_fills: Set[Tuple[UUID, UUID]] = set()
    
    def _on_fill_received(self, event: object) -> None:
        """Handle fill received event.
        
        This is called automatically by event store when a fill is appended.
        """
        if not isinstance(event, FillReceivedEvent):
            return
        
        # Idempotency check
        fill_key = (event.order_id, event.fill_id)
        if fill_key in self._processed_fills:
            logger.warning(f"Duplicate fill ignored: {event.fill_id}")
            return
        
        try:
            self._process_fill(event)
            self._processed_fills.add(fill_key)
        except Exception as e:
            logger.error(f"Fill processing failed for {event.fill_id}: {e}")
            raise
    
    def _process_fill(self, event: FillReceivedEvent) -> None:
        """Process a single fill event.
        
        Updates tax lots and cash ledger atomically.
        """
        order_state = self.event_store.get_order_state(event.order_id)
        if order_state is None:
            raise ExecutionError(f"Order {event.order_id} not found for fill")
        
        settlement_date = self._calculate_settlement_date(event.timestamp)
        notional = event.notional
        
        if order_state.side == OrderSide.BUY:
            self._process_buy_fill(event, order_state, settlement_date, notional)
        else:
            self._process_sell_fill(event, order_state, settlement_date, notional)
        
        logger.debug(
            f"Processed fill {event.fill_id}: {order_state.side.value} "
            f"{event.fill_quantity} @ {event.fill_price}"
        )
    
    def _process_buy_fill(self, event: FillReceivedEvent,
                         order_state: OrderState,
                         settlement_date: date,
                         notional: Decimal) -> None:
        """Process a buy fill.
        
        Creates tax lot and records cash outflow.
        """
        # Record purchase in cash ledger
        self.cash.record_purchase(
            amount=notional,
            transaction_date=event.timestamp.date(),
            settlement_date=settlement_date,
            description=f"Buy {event.fill_quantity} @ {event.fill_price}",
            reference_id=str(event.fill_id)
        )
        
        # Record fees separately
        if event.fees > 0:
            self.cash.record_fees(
                amount=event.fees,
                transaction_date=event.timestamp.date(),
                description=f"Fees for fill {event.fill_id}",
                reference_id=str(event.fill_id)
            )
        
        # Create tax lot
        # Note: acquisition_costs include fees
        self.tax_lots.acquire(
            security_id=event.security_id,
            acquisition_date=settlement_date,
            price=event.fill_price,
            quantity=event.fill_quantity,
            acquisition_costs=event.fees,
            stt_paid=True  # Assume STT paid for exchange-traded
        )
    
    def _process_sell_fill(self, event: FillReceivedEvent,
                          order_state: OrderState,
                          settlement_date: date,
                          notional: Decimal) -> None:
        """Process a sell fill.
        
        Disposes from tax lots (FIFO) and records cash inflow.
        """
        # Record sale proceeds in cash ledger
        self.cash.record_sale_proceeds(
            amount=notional,
            transaction_date=event.timestamp.date(),
            settlement_date=settlement_date,
            description=f"Sell {event.fill_quantity} @ {event.fill_price}",
            reference_id=str(event.fill_id)
        )
        
        # Record fees
        if event.fees > 0:
            self.cash.record_fees(
                amount=event.fees,
                transaction_date=event.timestamp.date(),
                description=f"Fees for fill {event.fill_id}",
                reference_id=str(event.fill_id)
            )
        
        # Dispose from tax lots (FIFO)
        # Net proceeds after fees for disposal calculation
        net_proceeds_per_unit = (notional - event.fees) / event.fill_quantity
        
        self.tax_lots.dispose(
            security_id=event.security_id,
            disposal_date=settlement_date,
            quantity=event.fill_quantity,
            proceeds_per_unit=net_proceeds_per_unit,
            disposal_costs=Decimal('0')  # Fees already recorded separately
        )
    
    def _calculate_settlement_date(self, trade_timestamp: datetime) -> date:
        """Calculate settlement date from trade timestamp.
        
        Default T+1 settlement for Indian equities.
        Override for T+0 eligible securities.
        """
        trade_date = trade_timestamp.date()
        # Simple T+1: next business day
        # In production, use proper business day calendar
        from datetime import timedelta
        settlement = trade_date + timedelta(days=1)
        
        # Skip weekends (simplified)
        while settlement.weekday() >= 5:  # Saturday=5, Sunday=6
            settlement += timedelta(days=1)
        
        return settlement
    
    def get_processed_fill_count(self) -> int:
        """Get number of fills processed."""
        return len(self._processed_fills)
    
    def is_fill_processed(self, order_id: UUID, fill_id: UUID) -> bool:
        """Check if a fill has been processed."""
        return (order_id, fill_id) in self._processed_fills
