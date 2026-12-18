"""Virtual portfolio management for paper trading."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from typing import Dict, List, Optional, Tuple, Any, Callable
from uuid import UUID
from dataclasses import dataclass, field
import logging

from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.opening_account_snapshot import OpeningAccountSnapshot, OpeningAccountSnapshotError
from quant_next.accounting.tax_aware_pnl import TaxAwarePnLComputer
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
    
    def __init__(
        self,
        initial_cash: Decimal = Decimal('1000000'),
        execution_journal_path: Optional[str] = None,
        security_symbol_resolver: Optional[Callable[[UUID], str]] = None,
        opening_account_snapshot: Optional[OpeningAccountSnapshot] = None,
    ):
        if opening_account_snapshot is not None and not isinstance(
            opening_account_snapshot, OpeningAccountSnapshot
        ):
            raise TypeError("opening_account_snapshot must be an OpeningAccountSnapshot or None")
        if opening_account_snapshot is not None and initial_cash != Decimal("0"):
            raise ValueError(
                "initial_cash must be zero when restoring an opening snapshot; "
                "the snapshot contains the complete opening cash history"
            )
        # Restore all opening accounting state BEFORE creating EventStore and
        # FillProcessor. Fill replay then projects only activity after the
        # immutable opening snapshot, avoiding duplicate opening lots/cash.
        self.tax_lots = TaxLotLedger()
        self.loss_pools = LossPoolManager()
        self.cash_ledger = CashLedger(initial_balance=initial_cash)
        if opening_account_snapshot is not None:
            opening_account_snapshot.restore(
                cash_ledger=self.cash_ledger,
                tax_lot_ledger=self.tax_lots,
                loss_pool_manager=self.loss_pools,
            )
        self.nav_calculator = NAVCalculator(self.cash_ledger, self.tax_lots)
        
        self.tax_aware_pnl = (
            TaxAwarePnLComputer(tax_lot_ledger=self.tax_lots)
            if security_symbol_resolver is not None else None
        )
        self.event_store = EventStore(journal_path=execution_journal_path)
        if opening_account_snapshot is not None:
            for event in self.event_store.get_all_events():
                event_timestamp = event.timestamp
                if event_timestamp.tzinfo is None or event_timestamp.utcoffset() is None:
                    event_timestamp = event_timestamp.replace(tzinfo=timezone.utc)
                event_day = event_timestamp.astimezone(ZoneInfo("Asia/Kolkata")).date()
                if event_day <= opening_account_snapshot.as_of:
                    self.event_store.close()
                    raise OpeningAccountSnapshotError(
                        "execution journal contains events on/before opening snapshot date; "
                        "restore from a snapshot that predates every journaled event"
                    )
        self.order_manager = OrderManager(self.event_store)
        self.fill_processor = FillProcessor(
            self.event_store, self.tax_lots, self.cash_ledger,
            tax_aware_pnl=self.tax_aware_pnl,
            symbol_resolver=security_symbol_resolver,
        )
        
        # Initialize risk authority
        self.risk_authority = RiskAuthority(
            self.tax_lots, self.cash_ledger, self.nav_calculator
        )
        # Pending orders are part of risk exposure. The current order is
        # excluded by ID inside RiskAuthority so it is not double-counted.
        self.risk_authority.order_manager = self.order_manager
        
        # State tracking
        self._initial_nav = (
            opening_account_snapshot.opening_nav
            if opening_account_snapshot is not None else initial_cash
        )
        self._peak_nav = self._initial_nav
        self._snapshots: List[PortfolioSnapshot] = []
        self._trade_date: Optional[date] = (
            opening_account_snapshot.as_of if opening_account_snapshot is not None else None
        )
        self._valuation_date: Optional[date] = (
            opening_account_snapshot.as_of if opening_account_snapshot is not None else None
        )
        self._valuation_prices: Dict[UUID, Decimal] = (
            dict(opening_account_snapshot.marks)
            if opening_account_snapshot is not None else {}
        )
        self._sector_by_security: Dict[UUID, str] = {}
        self._authorized_order_quantities: Dict[UUID, Decimal] = {}
        self._order_limit_prices: Dict[UUID, Optional[Decimal]] = {}
        # RiskAuthority reads this same dictionary when valuing outstanding
        # buy-limit commitments against available cash.
        self.risk_authority.order_limit_prices = self._order_limit_prices
        
        logger.info(f"PaperPortfolio initialized with cash={initial_cash}")
    
    def update_market_prices(self, security_prices: Dict[UUID, Decimal],
                             valuation_date: date) -> None:
        """Store the latest explicit marks used for NAV and pre-trade risk."""
        if type(valuation_date) is not date:
            raise TypeError("valuation_date must be a datetime.date")
        if self._valuation_date is not None and valuation_date < self._valuation_date:
            raise ValueError("paper portfolio valuation dates cannot move backwards")
        self._valuation_prices = dict(security_prices)
        self._valuation_date = valuation_date

    def set_sector_classifications(self, sector_by_security: Dict[UUID, str]) -> None:
        """Set the current PIT sector map used by independent risk revalidation.

        Securities without a supplied classification are placed in one shared
        UNCLASSIFIED bucket by RiskAuthority; missing labels never disable the
        sector-concentration veto.
        """
        if not isinstance(sector_by_security, dict):
            raise TypeError("sector_by_security must be a mapping")
        normalized: Dict[UUID, str] = {}
        for security_id, sector in sector_by_security.items():
            if not isinstance(security_id, UUID):
                raise TypeError("sector map keys must be instrument UUIDs")
            if not isinstance(sector, str) or not sector.strip():
                raise ValueError("sector classifications must be non-empty strings")
            normalized[security_id] = sector.strip().upper()
        self._sector_by_security = normalized

    @property
    def current_nav(self) -> Decimal:
        """Return NAV from cash and fully marked open positions.

        An incomplete valuation is not silently replaced with cash-only NAV.
        It returns zero so sizing logic fails closed until every holding is marked.
        """
        as_of = self._valuation_date or date.today()
        try:
            # This is the live paper book at its current simulated session.
            # Pass an explicit session quantity snapshot rather than asking the
            # generic NAV API to infer historical positions from mutable lots.
            position_quantities = {
                security_id: position["quantity"]
                for security_id, position in self.get_positions().items()
            }
            snapshot = self.nav_calculator.calculate_nav(
                as_of,
                self._valuation_prices,
                allow_incomplete=False,
                position_quantities=position_quantities,
            )
        except Exception as exc:
            logger.error("Current NAV unavailable; refusing cash-only fallback: %s", exc)
            return Decimal("0")
        return snapshot.nav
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
                    order_type: str = "limit",
                    security_prices: Optional[Dict[UUID, Decimal]] = None,
                    as_of: Optional[date] = None) -> Optional[UUID]:
        """Create, risk-authorize, and only then submit an order.

        If risk clips size, the original CREATED order is cancelled and a new
        order is created at the approved quantity. That replacement is
        independently re-authorized before submission. The submitted order's
        immutable original quantity therefore equals the approved quantity.
        """
        from quant_next.execution.events import OrderSide, OrderType

        # Validate the complete request before creating even a CREATED order.
        # Decimal NaN/Infinity and malformed valuation maps must never reach risk
        # calculations or leave audit events behind.
        if not isinstance(security_id, UUID):
            raise TypeError("security_id must be a canonical instrument UUID")
        if not isinstance(side, str):
            raise TypeError("side must be a string")
        if not isinstance(order_type, str):
            raise TypeError("order_type must be a string")
        side_key = side.lower()
        type_key = order_type.lower()
        if side_key not in {"buy", "sell"}:
            raise ValueError("side must be 'buy' or 'sell'")
        if type_key not in {"limit", "market"}:
            raise ValueError("order_type must be 'limit' or 'market'")
        if (
            not isinstance(quantity, Decimal)
            or not quantity.is_finite()
            or quantity <= 0
        ):
            raise ValueError("quantity must be a positive finite Decimal")
        if (
            not isinstance(price, Decimal)
            or not price.is_finite()
            or price <= 0
        ):
            raise ValueError("reference price must be a positive finite Decimal")
        if as_of is not None and type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date or None")

        side_enum = OrderSide.BUY if side_key == "buy" else OrderSide.SELL
        type_enum = OrderType.LIMIT if type_key == "limit" else OrderType.MARKET
        raw_valuation_prices = (
            self._valuation_prices if security_prices is None else security_prices
        )
        if not isinstance(raw_valuation_prices, dict):
            raise TypeError("security_prices must be a mapping keyed by instrument UUID")
        valuation_prices = dict(raw_valuation_prices)
        for mark_id, mark_price in valuation_prices.items():
            if not isinstance(mark_id, UUID):
                raise TypeError("security_prices keys must be instrument UUIDs")
            if (
                not isinstance(mark_price, Decimal)
                or not mark_price.is_finite()
                or mark_price <= 0
            ):
                raise ValueError("security_prices values must be positive finite Decimals")
        if as_of is None and self._valuation_date is None:
            # Interactive paper use has no supplied exchange-session clock.
            # Stamp order creation/submission at the actual current time so a
            # morning order is not timestamped at the future 15:30 close and
            # then rejected when its fill arrives before that close.
            submitted_at = datetime.now(ZoneInfo("Asia/Kolkata"))
            valuation_date = submitted_at.date()
        else:
            # Historical/backtest callers provide an explicit session date (or
            # a preloaded valuation date). Preserve the deterministic close
            # timestamp used by the point-in-time execution simulation.
            valuation_date = as_of or self._valuation_date
            submitted_at = datetime.combine(
                valuation_date,
                time(15, 30),
                tzinfo=ZoneInfo("Asia/Kolkata"),
            )
        created_at = submitted_at - timedelta(microseconds=1)

        # First create a non-routable CREATED order. Risk must approve it
        # before OrderSubmittedEvent can exist.
        order_id = self.order_manager.create_order(
            security_id=security_id,
            side=side_enum,
            order_type=type_enum,
            quantity=quantity,
            price=price if type_enum == OrderType.LIMIT else None,
            created_at=created_at,
        )
        order_state = self.order_manager.get_order(order_id)
        auth = self.risk_authority.authorize_order(
            order_state=order_state,
            current_price=price,
            security_prices=valuation_prices,
            as_of=valuation_date,
            sector_by_security=self._sector_by_security,
        )

        if not auth.authorized or auth.approved_quantity <= 0 or auth.approved_quantity > quantity:
            self.order_manager.reject_order(
                order_id,
                reason=f"Risk rejection: {auth.reason}",
                rejected_at=submitted_at,
            )
            logger.warning("Order %s rejected by risk: %s", order_id, auth.reason)
            return None

        approved_quantity = auth.approved_quantity
        if approved_quantity < quantity:
            # The original order is never submitted and can never be filled.
            self.order_manager.cancel_order(
                order_id,
                reason=f"Risk clipped {quantity} to {approved_quantity}; replace before submit"
            )
            replacement_id = self.order_manager.create_order(
                security_id=security_id,
                side=side_enum,
                order_type=type_enum,
                quantity=approved_quantity,
                price=price if type_enum == OrderType.LIMIT else None,
                created_at=created_at,
            )
            replacement_state = self.order_manager.get_order(replacement_id)
            replacement_auth = self.risk_authority.authorize_order(
                order_state=replacement_state,
                current_price=price,
                security_prices=valuation_prices,
                as_of=valuation_date,
                sector_by_security=self._sector_by_security,
            )
            if (not replacement_auth.authorized or
                    replacement_auth.approved_quantity != approved_quantity):
                if replacement_auth.authorized:
                    self.order_manager.cancel_order(
                        replacement_id,
                        reason="Risk revalidation produced a second clip; fail closed"
                    )
                else:
                    self.order_manager.reject_order(
                        replacement_id,
                        reason=f"Risk revalidation failed: {replacement_auth.reason}",
                        rejected_at=submitted_at,
                    )
                logger.error("Clipped order %s failed replacement revalidation", order_id)
                return None
            order_id = replacement_id

        # This is the first point at which the order becomes executable.
        self._authorized_order_quantities[order_id] = approved_quantity
        self._order_limit_prices[order_id] = (
            price if type_enum == OrderType.LIMIT else None
        )
        self.order_manager.submit_order(order_id, submitted_at=submitted_at)
        logger.info(
            "Risk-authorized order submitted: %s %s %s @ %s",
            order_id, side_key, approved_quantity, price
        )
        return order_id

    def get_order_limit_price(self, order_id: UUID) -> Optional[Decimal]:
        """Return the order's original limit price from event history."""
        persisted = self.order_manager.get_order_limit_price(order_id)
        if persisted is not None:
            return persisted
        return self._order_limit_prices.get(order_id)
    def record_fill(self, order_id: UUID, fill_quantity: Decimal,
                   fill_price: Decimal, fees: Decimal = Decimal('0'),
                   execution_metadata: Optional[Dict[str, Any]] = None,
                   fill_timestamp: Optional[datetime] = None) -> bool:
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
        # Validate broker fill facts before risk evaluation or event creation.
        if not isinstance(fill_quantity, Decimal) or not fill_quantity.is_finite() or fill_quantity <= 0:
            raise ValueError("fill_quantity must be a positive finite Decimal")
        if not isinstance(fill_price, Decimal) or not fill_price.is_finite() or fill_price <= 0:
            raise ValueError("fill_price must be a positive finite Decimal")
        if not isinstance(fees, Decimal) or not fees.is_finite() or fees < 0:
            raise ValueError("fees must be a non-negative finite Decimal")
        if fill_timestamp is not None and (
            not isinstance(fill_timestamp, datetime)
            or fill_timestamp.tzinfo is None
            or fill_timestamp.utcoffset() is None
        ):
            raise ValueError("fill_timestamp must be a timezone-aware datetime")
        if execution_metadata is not None and not isinstance(execution_metadata, dict):
            raise TypeError("execution_metadata must be a mapping")
        # The paper execution boundary accepts only orders approved and
        # submitted through this portfolio's independent risk authority.
        authorized_quantity = self._authorized_order_quantities.get(order_id)
        state = self.order_manager.get_order(order_id)
        if (authorized_quantity is None or state is None or
                state.status.value not in {"submitted", "partially_filled"}):
            logger.error("Fill rejected for order without active risk authorization: %s", order_id)
            return False
        if fill_quantity <= 0 or state.filled_quantity + fill_quantity > authorized_quantity:
            logger.error("Fill quantity exceeds risk-authorized remainder for order %s", order_id)
            return False

        # Revalidate immediately before the execution boundary. Limits, cash,
        # pending orders, marks, and holdings may have changed since submission.
        current_marks = dict(self._valuation_prices)
        current_marks[state.security_id] = fill_price
        revalidation = self.risk_authority.authorize_order(
            order_state=state,
            current_price=fill_price,
            security_prices=current_marks,
            as_of=self._valuation_date or date.today(),
            sector_by_security=self._sector_by_security,
        )
        if (not revalidation.authorized or
                revalidation.approved_quantity < state.remaining_quantity):
            reason = (
                f"Pre-fill risk revalidation failed: {revalidation.reason}"
                if not revalidation.authorized
                else "Pre-fill risk revalidation reduced the remaining quantity"
            )
            logger.warning("Cancelling order %s: %s", order_id, reason)
            self.order_manager.cancel_order(order_id, reason=reason)
            self._authorized_order_quantities.pop(order_id, None)
            self._order_limit_prices.pop(order_id, None)
            return False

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
                fees=fees,
                metadata=execution_metadata,
                fill_timestamp=fill_timestamp,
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
        # Keep the valuation map used by both portfolio reporting and risk.
        self.update_market_prices(security_prices, trade_date)
        # Calculate NAV
        position_quantities = {
            security_id: position["quantity"]
            for security_id, position in self.get_positions().items()
        }
        nav_snapshot = self.nav_calculator.calculate_nav(
            trade_date,
            security_prices,
            position_quantities=position_quantities,
        )
        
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
        position_quantities = {
            security_id: position["quantity"]
            for security_id, position in self.get_positions().items()
        }
        nav_snap = self.nav_calculator.calculate_nav(
            self._trade_date or date.today(),
            {},
            allow_incomplete=True,
            position_quantities=position_quantities,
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
