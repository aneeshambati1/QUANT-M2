"""Virtual portfolio management for paper trading."""

from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass, field
import logging

from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.loss_pools import LossPoolManager
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator, NAVSnapshot
from quant_next.execution.event_store import EventStore
from quant_next.execution.order_manager import OrderManager
from quant_next.execution.fill_processor import FillProcessor
from quant_next.risk.authority import RiskAuthority
from quant_next.core.exceptions import DuplicateEventError, ExecutionError

logger = logging.getLogger(__name__)


@dataclass
class PortfolioSnapshot:
    """Point-in-time portfolio snapshot.
    
    Captures complete state for auditing and restart recovery.
    """
    timestamp: datetime
    nav: Decimal
    cash_settled: Decimal
    cash_unsettled: Decimal
    securities_value: Decimal
    num_positions: int
    pending_orders: int
    peak_nav: Decimal
    current_drawdown: Decimal
    daily_pnl: Decimal
    cumulative_pnl: Decimal
    
    def to_dict(self) -> Dict:
        """Serialize for storage."""
        return {
            'timestamp': self.timestamp.isoformat(),
            'nav': str(self.nav),
            'cash_settled': str(self.cash_settled),
            'cash_unsettled': str(self.cash_unsettled),
            'securities_value': str(self.securities_value),
            'num_positions': self.num_positions,
            'pending_orders': self.pending_orders,
            'peak_nav': str(self.peak_nav),
            'current_drawdown': str(self.current_drawdown),
            'daily_pnl': str(self.daily_pnl),
            'cumulative_pnl': str(self.cumulative_pnl)
        }


class PaperPortfolio:
    """Virtual portfolio for paper trading.
    
    Integrates all accounting layers into a single coherent view.
    Provides the interface between strategy logic and execution.
    
    Key invariants:
    - All positions tracked through tax lot ledger
    - All cash movements through cash ledger
    - All orders through event-sourced order manager
    - All trades authorized by risk authority
    - NAV always reconciles to components
    """
    
    def __init__(self, initial_cash: Decimal = Decimal('1000000')):
        # Initialize accounting layers
        self.tax_lots = TaxLotLedger()
        self.loss_pools = LossPoolManager()
        self.cash_ledger = CashLedger(initial_balance=initial_cash)
        self.nav_calculator = NAVCalculator(self.cash_ledger, self.tax_lots)
        
        # Initialize execution layer
        self.event_store = EventStore()
        self.order_manager = OrderManager(self.event_store)
        # D5: wire accounting into the actual fill event flow. Every
        # FILL_RECEIVED event drives cash + tax-lot accounting through
        # ledger-boundary idempotent references.
        self.fill_processor = FillProcessor(
            self.event_store, self.tax_lots, self.cash_ledger
        )
        
        # Initialize risk authority
        self.risk_authority = RiskAuthority(
            self.tax_lots, self.cash_ledger, self.nav_calculator
        )
        
        # State tracking
        self._initial_nav = initial_cash
        self._peak_nav = initial_cash
        self._snapshots: List[PortfolioSnapshot] = []
        self._trade_date: Optional[date] = None
        
        logger.info(f"PaperPortfolio initialized with cash={initial_cash}")
    
    @property
    def current_nav(self) -> Decimal:
        """Get current NAV estimate (uses last known prices)."""
        position = self.cash_ledger.get_position()
        # Simplified: cash only until prices are provided
        return position.settled_cash + position.unsettled_receivables
    
    @property
    def available_cash(self) -> Decimal:
        """Ledger-available cash (settled minus restricted).
        
        D8: this is availability, NOT orderable buying power. The 1%
        policy reserve belongs to get_buying_power(), exposed separately.
        """
        return self.cash_ledger.get_position().available_cash
    
    def get_buying_power(self, reserve_pct: Decimal = Decimal('0.01')) -> Decimal:
        """Orderable buying power after the policy reserve."""
        return self.cash_ledger.get_buying_power(reserve_pct=reserve_pct)
    
    @property
    def current_drawdown(self) -> Decimal:
        """Get current drawdown from peak."""
        nav = self.current_nav
        if self._peak_nav > 0:
            return max(Decimal('0'), (self._peak_nav - nav) / self._peak_nav)
        return Decimal('0')
    
    def submit_order(self, security_id: UUID, side: str,
                    quantity: Decimal, price: Decimal,
                    order_type: str = "limit") -> Optional[UUID]:
        """Submit an order through risk authority.
        
        Args:
            security_id: Security to trade
            side: 'buy' or 'sell'
            quantity: Order quantity
            price: Limit price (or reference price for market)
            order_type: 'limit' or 'market'
            
        Returns:
            Order ID if authorized, None if rejected
        """
        from quant_next.execution.events import OrderSide, OrderType
        
        side_enum = OrderSide.BUY if side.lower() == 'buy' else OrderSide.SELL
        type_enum = OrderType.LIMIT if order_type == 'limit' else OrderType.MARKET
        
        # Create order
        order_id = self.order_manager.create_order(
            security_id=security_id,
            side=side_enum,
            order_type=type_enum,
            quantity=quantity,
            price=price if type_enum == OrderType.LIMIT else None
        )
        
        # Submit to venue
        self.order_manager.submit_order(order_id)
        
        # Get order state for risk check
        order_state = self.order_manager.get_order(order_id)
        
        # Authorize through risk authority
        auth = self.risk_authority.authorize_order(
            order_state=order_state,
            current_price=price
        )
        
        if not auth.authorized:
            logger.warning(
                f"Order {order_id} rejected by risk: {auth.reason}"
            )
            self.order_manager.cancel_order(order_id, reason="Risk rejection")
            return None
        
        # If modified, update order (in production, would amend)
        if auth.is_modified:
            logger.info(
                f"Order {order_id} modified: {auth.original_quantity} -> "
                f"{auth.approved_quantity}"
            )
            # Note: In full implementation, would cancel and recreate
            # For now, log the modification
        
        logger.info(f"Order {order_id} authorized: {side} {quantity} @ {price}")
        return order_id
    
    def record_fill(self, order_id: UUID, fill_quantity: Decimal,
                   fill_price: Decimal, fees: Decimal = Decimal('0')) -> bool:
        """Record a fill against an authorized order.
        
        Args:
            order_id: Order being filled
            fill_quantity: Quantity filled
            fill_price: Fill price
            fees: Transaction fees
            
        Returns:
            True if the fill was recorded AND all accounting delivered.
            False for ordinary rejection (duplicate/terminal order) —
            an expected outcome, ledgers unchanged.
            
        Raises:
            ExecutionError: On accounting-integrity failure. Never
                silently converted into a normal rejected order; the
                failed delivery remains visible in the event store and
                is retryable after correction (fail-stop).
        """
        # Fail-stop: do not compound divergence on top of an unresolved
        # accounting failure from an earlier fill.
        if self.event_store.has_critical_failures():
            raise ExecutionError(
                "Accounting integrity failure outstanding; "
                "reconcile/retry failed deliveries before new fills"
            )
        try:
            self.order_manager.record_fill(
                order_id=order_id,
                fill_quantity=fill_quantity,
                fill_price=fill_price,
                fees=fees
            )
        except (DuplicateEventError, ExecutionError) as e:
            # Ordinary rejection (duplicate fill / terminal order).
            logger.warning(f"Fill rejected: {e}")
            return False
        
        # The event is appended; verify accounting actually delivered.
        if self.event_store.has_critical_failures():
            failures = [f for f in self.event_store.get_failed_deliveries()
                        if f['critical']]
            raise ExecutionError(
                f"Fill {order_id} recorded but ACCOUNTING FAILED "
                f"(fail-stop, retryable): {failures}"
            )
        
        logger.info(
            f"Fill recorded: order={order_id}, qty={fill_quantity}, "
            f"price={fill_price}"
        )
        return True
    
    def retry_failed_accounting(self) -> Dict[str, int]:
        """Retry failed critical accounting deliveries after correction.
        
        Ledger-boundary references guarantee completed legs never repeat.
        """
        return self.event_store.retry_failed_deliveries(critical_only=True)
    
    def reconcile_accounting(self) -> List[str]:
        """Reconcile fill events against cash and tax-lot accounting."""
        problems = self.fill_processor.reconcile()
        for f in self.event_store.get_failed_deliveries():
            if f['critical']:
                problems.append(
                    f"Undelivered critical accounting for event {f['event_id']}"
                )
        return problems
    
    def take_snapshot(self, security_prices: Dict[UUID, Decimal],
                     trade_date: date) -> PortfolioSnapshot:
        """Take a point-in-time portfolio snapshot.
        
        Args:
            security_prices: Current prices by security ID
            trade_date: Valuation date
            
        Returns:
            PortfolioSnapshot
        """
        # Calculate NAV
        nav_snapshot = self.nav_calculator.calculate_nav(trade_date, security_prices)
        
        # Update peak
        if nav_snapshot.nav > self._peak_nav:
            self._peak_nav = nav_snapshot.nav
        
        # Calculate P&L
        prev_nav = self._snapshots[-1].nav if self._snapshots else self._initial_nav
        daily_pnl = nav_snapshot.nav - prev_nav
        cumulative_pnl = nav_snapshot.nav - self._initial_nav
        
        # Count active orders
        pending = len(self.order_manager.get_active_orders())
        
        snapshot = PortfolioSnapshot(
            timestamp=datetime.utcnow(),
            nav=nav_snapshot.nav,
            cash_settled=nav_snapshot.settled_cash,
            cash_unsettled=nav_snapshot.unsettled_receivables,
            securities_value=nav_snapshot.securities_value,
            num_positions=nav_snapshot.position_count,
            pending_orders=pending,
            peak_nav=self._peak_nav,
            current_drawdown=self.current_drawdown,
            daily_pnl=daily_pnl,
            cumulative_pnl=cumulative_pnl
        )
        
        self._snapshots.append(snapshot)
        self._trade_date = trade_date
        
        logger.debug(
            f"Snapshot {trade_date}: NAV={nav_snapshot.nav:.2f}, "
            f"P&L={daily_pnl:+.2f}"
        )
        
        return snapshot
    
    def get_positions(self) -> Dict[UUID, Dict]:
        """Get all current positions."""
        positions = {}
        
        for lot in self.tax_lots._lots.values():
            if lot.remaining_quantity > 0:
                sec_id = lot.security_id
                if sec_id not in positions:
                    positions[sec_id] = {
                        'quantity': Decimal('0'),
                        'cost_basis': Decimal('0'),
                        'lots': []
                    }
                
                positions[sec_id]['quantity'] += lot.remaining_quantity
                positions[sec_id]['cost_basis'] += lot.total_cost_basis
                positions[sec_id]['lots'].append({
                    'lot_id': lot.lot_id,
                    'acquisition_date': lot.acquisition_date,
                    'quantity': lot.remaining_quantity,
                    'cost_per_unit': lot.cost_basis_per_unit
                })
        
        return positions
    
    def get_summary(self) -> Dict:
        """Get portfolio summary."""
        cash_pos = self.cash_ledger.get_position()
        
        return {
            'nav': str(self.current_nav),
            'cash_settled': str(cash_pos.settled_cash),
            'cash_available': str(cash_pos.available_cash),
            'num_positions': len(self.get_positions()),
            'pending_orders': len(self.order_manager.get_active_orders()),
            'peak_nav': str(self._peak_nav),
            'drawdown': str(self.current_drawdown),
            'cumulative_pnl': str(
                self.current_nav - self._initial_nav
            ),
            'total_snapshots': len(self._snapshots)
        }
    
    def validate_integrity(self) -> List[str]:
        """Validate portfolio integrity.
        
        Returns:
            List of validation errors (empty if valid)
        """
        errors = []
        
        # Check cash ledger
        cash_errors = self.cash_ledger.validate_invariants()
        errors.extend([f"Cash: {e}" for e in cash_errors])
        
        # Check tax lots
        lot_errors = self.tax_lots.validate_fifo_integrity()
        errors.extend([f"TaxLot: {e}" for e in lot_errors])
        
        # Check NAV reconciliation against the full D2 identity using
        # the current ledgers (snapshot fields alone omit liabilities).
        nav_snap = self.nav_calculator.calculate_nav(
            self._trade_date or date.today(), {}, allow_incomplete=True
        )
        expected_nav = (
            nav_snap.settled_cash +
            nav_snap.unsettled_receivables +
            nav_snap.securities_value -
            nav_snap.unsettled_payables -
            nav_snap.accrued_fees -
            nav_snap.tax_accruals
        )
        if abs(nav_snap.nav - expected_nav) > Decimal('0.01'):
            errors.append(
                f"NAV mismatch: {nav_snap.nav} vs {expected_nav}"
            )
        
        # Accounting delivery must be complete (D5)
        errors.extend(self.reconcile_accounting())
        
        return errors
