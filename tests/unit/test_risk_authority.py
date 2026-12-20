"""Unit tests for risk authority."""

import pytest
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.risk.authority import RiskAuthority, RiskAuthorization
from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity, DefaultLimits
from quant_next.risk.events import RiskAction
from quant_next.execution.events import OrderState, OrderSide, OrderType, OrderStatus
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator


class TestRiskAuthority:
    """Test suite for RiskAuthority."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.tax_lots = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('1000000'))
        self.nav_calc = NAVCalculator(self.cash, self.tax_lots)
        self.authority = RiskAuthority(
            self.tax_lots, self.cash, self.nav_calc
        )
        self.security_id = uuid4()
    
    def _create_order_state(self, side=OrderSide.BUY, 
                           quantity=Decimal('100')) -> OrderState:
        """Helper to create order state."""
        return OrderState(
            order_id=uuid4(),
            security_id=self.security_id,
            side=side,
            order_type=OrderType.LIMIT,
            original_quantity=quantity,
            remaining_quantity=quantity,
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1
        )
    
    def test_risk_nav_uses_explicit_current_lot_quantities(self):
        security_id = uuid4()
        valuation_date = date(2026, 1, 1)
        cash = CashLedger(
            initial_balance=Decimal("10000"),
            as_of=valuation_date,
        )
        lots = TaxLotLedger()
        lots.acquire(
            security_id=security_id,
            acquisition_date=valuation_date,
            price=Decimal("100"),
            quantity=Decimal("10"),
        )
        calculator = NAVCalculator(cash, lots)
        authority = RiskAuthority(lots, cash, calculator)

        nav = authority._estimate_nav(
            Decimal("100"),
            security_id,
            security_prices={security_id: Decimal("100")},
            as_of=date(2026, 1, 2),
        )

        assert nav == Decimal("11000")

    def test_approve_small_buy_order(self):
        """Test approving a small buy order within limits."""
        order = self._create_order_state(quantity=Decimal('100'))
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('50')
        )
        
        assert auth.authorized
        assert auth.approved_quantity == Decimal('100')
    
    def test_reject_oversized_order(self):
        """Test rejecting order that exceeds position limit."""
        # Set very tight position limit
        from quant_next.risk.limits import RiskLimit
        tight_limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.001'),  # 0.1% - very tight
            severity=LimitSeverity.HARD,
            scope='security'
        )
        self.authority._limits[tight_limit.limit_id] = tight_limit
        
        # Try to buy large position
        order = self._create_order_state(quantity=Decimal('10000'))
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('100')
        )
        
        assert not auth.authorized
        assert "HARD LIMIT" in auth.reason
    
    def test_sell_always_approved(self):
        """Test that sell orders are generally approved."""
        # First create a position
        self.tax_lots.acquire(
            security_id=self.security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('100')
        )
        
        # Now try to sell
        order = self._create_order_state(
            side=OrderSide.SELL, quantity=Decimal('100')
        )
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('55')
        )
        
        assert auth.authorized
    
    def test_emergency_halt_blocks_buys_but_allows_risk_reducing_sells(self):
        """A halt blocks new exposure while allowing liquidation of owned shares."""
        self.tax_lots.acquire(
            security_id=self.security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('100')
        )
        self.authority.emergency_halt("Test emergency")

        assert self.authority.is_halted

        buy = self._create_order_state(quantity=Decimal('10'))
        buy_auth = self.authority.authorize_order(buy, current_price=Decimal('50'))
        assert not buy_auth.authorized
        assert "halted" in buy_auth.reason.lower()

        sell = self._create_order_state(side=OrderSide.SELL, quantity=Decimal('40'))
        sell_auth = self.authority.authorize_order(sell, current_price=Decimal('50'))
        assert sell_auth.authorized
        assert sell_auth.approved_quantity == Decimal('40')

        oversell = self._create_order_state(side=OrderSide.SELL, quantity=Decimal('101'))
        oversell_auth = self.authority.authorize_order(oversell, current_price=Decimal('50'))
        assert not oversell_auth.authorized
        assert "insufficient position" in oversell_auth.reason.lower()
    
    def test_resume_after_halt(self):
        """Test resuming after halt."""
        self.authority.emergency_halt("Test")
        assert self.authority.is_halted
        
        success = self.authority.resume_after_drawdown(
            reason="Test resolved",
            approved_by="admin"
        )
        
        assert success
        assert not self.authority.is_halted
    
    def test_drawdown_tracking(self):
        """Test drawdown monitoring."""
        # Set initial peak
        self.authority.update_drawdown(Decimal('1000000'))
        assert self.authority.current_drawdown == Decimal('0')
        
        # NAV drops
        self.authority.update_drawdown(Decimal('900000'))
        assert self.authority.current_drawdown == Decimal('0.10')  # 10%
        
        # NAV recovers partially
        self.authority.update_drawdown(Decimal('950000'))
        assert self.authority.current_drawdown == Decimal('0.05')  # 5% from peak
        
        # New peak
        self.authority.update_drawdown(Decimal('1100000'))
        assert self.authority.current_drawdown == Decimal('0')
    
    def test_risk_events_logged(self):
        """Test that risk events are properly logged."""
        order = self._create_order_state(quantity=Decimal('100'))
        
        self.authority.authorize_order(
            order, current_price=Decimal('50')
        )
        
        stats = self.authority.get_event_statistics()
        assert stats['total_events'] > 0
    
    def test_insufficient_cash_rejected(self):
        """Test rejection when insufficient cash."""
        # Drain cash
        self.cash.record_purchase(
            amount=Decimal('999000'),
            transaction_date=datetime.utcnow().date(),
            settlement_date=datetime.utcnow().date()
        )
        
        # Try to buy more than available
        order = self._create_order_state(quantity=Decimal('1000'))
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('100')  # Needs 100,000
        )
        
        # Should fail buying power check
        assert not auth.authorized or auth.approved_quantity < Decimal('1000')

    def test_cash_reserve_includes_proposed_buy_value(self):
        """The hard cash floor applies after the proposed order, not before it."""
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.CASH_RESERVE,
            threshold=Decimal("0.05"),
            severity=LimitSeverity.HARD,
            scope="portfolio",
        )
        cash = CashLedger(initial_balance=Decimal("100000"))
        lots = TaxLotLedger()
        authority = RiskAuthority(
            lots, cash, NAVCalculator(cash, lots), initial_limits=[limit]
        )
        security_id = uuid4()
        order = OrderState(
            order_id=uuid4(),
            security_id=security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            original_quantity=Decimal("960"),
            remaining_quantity=Decimal("960"),
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1,
        )

        auth = authority.authorize_order(order, Decimal("100"))

        assert not auth.authorized
        assert "cash reserve" in auth.reason.lower()

    def test_pending_buys_reduce_available_cash_before_new_authorization(self):
        """Two unfilled buys cannot independently consume the same cash."""
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.CASH_RESERVE,
            threshold=Decimal("0.05"),
            severity=LimitSeverity.HARD,
            scope="portfolio",
        )
        cash = CashLedger(initial_balance=Decimal("100000"))
        lots = TaxLotLedger()
        authority = RiskAuthority(
            lots, cash, NAVCalculator(cash, lots), initial_limits=[limit]
        )
        pending_security = uuid4()
        pending = OrderState(
            order_id=uuid4(),
            security_id=pending_security,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            original_quantity=Decimal("600"),
            remaining_quantity=Decimal("600"),
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1,
        )

        class PendingOrderManager:
            def get_active_orders(self):
                return [pending]

            def get_pending_buy_quantity(self, security_id, exclude_order_id=None):
                if security_id == pending.security_id and exclude_order_id != pending.order_id:
                    return pending.remaining_quantity
                return Decimal("0")

            def get_order_limit_price(self, order_id):
                return Decimal("150") if order_id == pending.order_id else None

        authority.order_manager = PendingOrderManager()
        # The current mark is 100, but the immutable creation event price is 150.
        # Cash reservation must use 600 * 150, not 600 * 100.
        new_order = OrderState(
            order_id=uuid4(),
            security_id=uuid4(),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            original_quantity=Decimal("100"),
            remaining_quantity=Decimal("100"),
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1,
        )

        auth = authority.authorize_order(
            new_order,
            Decimal("100"),
            security_prices={pending_security: Decimal("100")},
        )

        assert not auth.authorized
        assert "cash reserve" in auth.reason.lower() or "buying power" in auth.reason.lower()

    def test_unmarked_pending_buy_is_rejected_without_optional_cash_limit(self):
        """Unknown pending commitments are a veto even when no cash floor is configured."""
        from quant_next.execution.order_manager import OrderManager
        from quant_next.execution.event_store import EventStore

        cash = CashLedger(initial_balance=Decimal("100000"))
        lots = TaxLotLedger()
        authority = RiskAuthority(
            lots, cash, NAVCalculator(cash, lots), initial_limits=[]
        )
        event_store = EventStore()
        manager = OrderManager(event_store)
        pending_security = uuid4()
        pending_id = manager.create_order(
            security_id=pending_security,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("900"),
            price=Decimal("100"),
        )
        manager.submit_order(pending_id)
        proposed_id = manager.create_order(
            security_id=uuid4(),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("10"),
            price=Decimal("100"),
        )
        authority.order_manager = manager

        auth = authority.authorize_order(
            manager.get_order(proposed_id),
            Decimal("100"),
            security_prices=None,
        )

        assert not auth.authorized
        assert "pending buy commitments lack current marks" in auth.reason.lower()
        event_store.close()

    def test_same_security_pending_buy_uses_current_decision_price_as_mark(self):
        """The proposed security's current price also marks its earlier pending buys."""
        from quant_next.execution.order_manager import OrderManager
        from quant_next.execution.event_store import EventStore

        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.CASH_RESERVE,
            threshold=Decimal("0.05"),
            severity=LimitSeverity.HARD,
            scope="portfolio",
        )
        cash = CashLedger(initial_balance=Decimal("100000"))
        lots = TaxLotLedger()
        authority = RiskAuthority(
            lots, cash, NAVCalculator(cash, lots), initial_limits=[limit]
        )
        security_id = uuid4()
        event_store = EventStore()
        manager = OrderManager(event_store)
        pending_id = manager.create_order(
            security_id=security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("100"),
            price=Decimal("100"),
        )
        manager.submit_order(pending_id)
        current_order_id = manager.create_order(
            security_id=security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("100"),
            price=Decimal("100"),
        )
        current_state = manager.get_order(current_order_id)
        authority.order_manager = manager

        auth = authority.authorize_order(
            current_state,
            Decimal("100"),
            # No portfolio-wide security_prices map. The current instrument
            # price supplied for this decision is sufficient for both orders.
            security_prices=None,
        )

        assert auth.authorized
        event_store.close()

    def test_gross_exposure_limit_is_independently_enforced(self):
        """Gross exposure includes holdings plus the proposed order."""
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.GROSS_EXPOSURE,
            threshold=Decimal("0.20"),
            severity=LimitSeverity.HARD,
            scope="portfolio",
        )
        cash = CashLedger(initial_balance=Decimal("1000"))
        lots = TaxLotLedger()
        held_security = uuid4()
        new_security = uuid4()
        lots.acquire(
            security_id=held_security,
            acquisition_date=date.today(),
            price=Decimal("100"),
            quantity=Decimal("1"),
        )
        authority = RiskAuthority(
            lots, cash, NAVCalculator(cash, lots), initial_limits=[limit]
        )
        order = OrderState(
            order_id=uuid4(),
            security_id=new_security,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            original_quantity=Decimal("2"),
            remaining_quantity=Decimal("2"),
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1,
        )

        auth = authority.authorize_order(
            order,
            Decimal("100"),
            security_prices={
                held_security: Decimal("100"),
                new_security: Decimal("100"),
            },
        )

        assert not auth.authorized
        assert "gross exposure" in auth.reason.lower()

    def test_sector_concentration_fails_closed_on_missing_held_sector(self):
        """An unknown incumbent sector cannot be excluded from a known-sector cap."""
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.SECTOR_CONCENTRATION,
            threshold=Decimal("0.15"),
            severity=LimitSeverity.HARD,
            scope="sector",
        )
        cash = CashLedger(initial_balance=Decimal("1000"))
        lots = TaxLotLedger()
        held_security = uuid4()
        new_security = uuid4()
        lots.acquire(
            security_id=held_security,
            acquisition_date=date.today(),
            price=Decimal("100"),
            quantity=Decimal("1"),
        )
        authority = RiskAuthority(
            lots, cash, NAVCalculator(cash, lots), initial_limits=[limit]
        )
        order = OrderState(
            order_id=uuid4(),
            security_id=new_security,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            original_quantity=Decimal("1"),
            remaining_quantity=Decimal("1"),
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1,
        )

        auth = authority.authorize_order(
            order,
            Decimal("100"),
            security_prices={
                held_security: Decimal("100"),
                new_security: Decimal("100"),
            },
            sector_by_security={new_security: "INDUSTRIALS"},
        )

        assert not auth.authorized
        assert "sector industrials exposure" in auth.reason.lower()

    def test_sector_concentration_is_independently_enforced(self):
        """Same-sector holdings plus a new order cannot exceed the hard sector cap."""
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.SECTOR_CONCENTRATION,
            threshold=Decimal("0.15"),
            severity=LimitSeverity.HARD,
            scope="sector",
        )
        cash = CashLedger(initial_balance=Decimal("1000"))
        lots = TaxLotLedger()
        held_security = uuid4()
        new_security = uuid4()
        lots.acquire(
            security_id=held_security,
            acquisition_date=date.today(),
            price=Decimal("100"),
            quantity=Decimal("1"),
        )
        authority = RiskAuthority(
            lots, cash, NAVCalculator(cash, lots), initial_limits=[limit]
        )
        order = OrderState(
            order_id=uuid4(),
            security_id=new_security,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            original_quantity=Decimal("1"),
            remaining_quantity=Decimal("1"),
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1,
        )

        auth = authority.authorize_order(
            order,
            Decimal("100"),
            security_prices={
                held_security: Decimal("100"),
                new_security: Decimal("100"),
            },
            sector_by_security={
                held_security: "INDUSTRIALS",
                new_security: "INDUSTRIALS",
            },
        )

        assert not auth.authorized
        assert "sector" in auth.reason.lower()


class TestRiskAuthorityEventIdentity:
    """Regression tests: every risk event gets a distinct random UUID."""

    def setup_method(self):
        """Set up test fixtures (self-contained; no inherited helpers)."""
        self.tax_lots = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('1000000'))
        self.nav_calc = NAVCalculator(self.cash, self.tax_lots)
        self.authority = RiskAuthority(
            self.tax_lots, self.cash, self.nav_calc
        )
        self.security_id = uuid4()
        self.sell_security_id = uuid4()
        # Position on a separate security for sell authorizations, so buy
        # checks are not affected by an existing position in the same name.
        self.tax_lots.acquire(
            security_id=self.sell_security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('1000')
        )

    def _create_order_state(self, side=OrderSide.BUY,
                           quantity=Decimal('100')) -> OrderState:
        """Helper to create order state using the real OrderState definition."""
        security_id = (self.sell_security_id if side == OrderSide.SELL
                       else self.security_id)
        return OrderState(
            order_id=uuid4(),
            security_id=security_id,
            side=side,
            order_type=OrderType.LIMIT,
            original_quantity=quantity,
            remaining_quantity=quantity,
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1
        )

    def test_repeated_buy_authorizations_distinct_uuids(self):
        """Repeated buy authorizations get distinct event UUIDs."""
        ids = []
        for _ in range(5):
            order = self._create_order_state(quantity=Decimal('100'))
            auth = self.authority.authorize_order(
                order, current_price=Decimal('50'),
                security_prices={self.sell_security_id: Decimal('55')},
                as_of=datetime.utcnow().date()
            )
            assert auth.authorized
            ids.append(auth.event_id)
        assert len(set(ids)) == 5
        # All are proper random (version 4) UUIDs, not hash-derived
        for event_id in ids:
            assert event_id.version == 4

    def test_repeated_sell_authorizations_distinct_uuids(self):
        """Repeated sell approvals of the same order get distinct UUIDs."""
        order = self._create_order_state(side=OrderSide.SELL, quantity=Decimal('100'))
        ids = []
        for _ in range(5):
            auth = self.authority.authorize_order(order, current_price=Decimal('55'))
            assert auth.authorized
            ids.append(auth.event_id)
        assert len(set(ids)) == 5
        for event_id in ids:
            assert event_id.version == 4

    def test_repeated_rejections_distinct_uuids(self):
        """Repeated rejections of the same order get distinct UUIDs."""
        tight_limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.001'),
            severity=LimitSeverity.HARD,
            scope='security'
        )
        self.authority._limits[tight_limit.limit_id] = tight_limit
        order = self._create_order_state(quantity=Decimal('10000'))
        ids = []
        for _ in range(5):
            auth = self.authority.authorize_order(order, current_price=Decimal('100'))
            assert not auth.authorized
            ids.append(auth.event_id)
        assert len(set(ids)) == 5
        for event_id in ids:
            assert event_id.version == 4

    def test_halt_and_resume_events_distinct_uuids(self):
        """Emergency halt / resume cycles produce distinct event UUIDs."""
        from quant_next.risk.events import RiskEventType
        for i in range(3):
            self.authority.emergency_halt(f"cycle {i}")
            assert self.authority.is_halted
            assert self.authority.resume_after_drawdown("resolved", "admin")
            assert not self.authority.is_halted
        halts = self.authority.event_logger.get_events_by_type(RiskEventType.EMERGENCY_HALT)
        resumes = self.authority.event_logger.get_events_by_type(RiskEventType.DRAWDOWN_RECOVERY)
        assert len(halts) == 3
        assert len(resumes) == 3
        assert len({e.event_id for e in halts}) == 3
        assert len({e.event_id for e in resumes}) == 3

    def test_event_logger_retains_all_events(self):
        """Logger list and index retain every event with unique IDs."""
        orders = [self._create_order_state(quantity=Decimal('100')) for _ in range(4)]
        returned_ids = []
        for order in orders:
            auth = self.authority.authorize_order(
                order, current_price=Decimal('50'),
                security_prices={self.sell_security_id: Decimal('55')},
                as_of=datetime.utcnow().date()
            )
            assert auth.authorized
            returned_ids.append(auth.event_id)

        logger_ = self.authority.event_logger
        # Each authorization logs a check-passed event plus an approval event
        events = []
        for order in orders:
            order_events = logger_.get_events_for_order(order.order_id)
            assert len(order_events) == 2
            events.extend(order_events)
        assert len(events) == 8
        all_ids = [e.event_id for e in events]
        assert len(set(all_ids)) == len(all_ids)
        # Index maps each event id to its exact position in the event list
        for idx, event in enumerate(logger_._events):
            assert logger_._event_index[event.event_id] == idx
        # Returned authorization ids are present in the log
        logged_ids = set(all_ids)
        for event_id in returned_ids:
            assert event_id in logged_ids
        stats = self.authority.get_event_statistics()
        assert stats['total_events'] == len(logger_._events)

    def test_sell_without_position_still_rejected(self):
        """Existing risk decision preserved: oversell is rejected."""
        order = self._create_order_state(side=OrderSide.SELL, quantity=Decimal('5000'))
        auth = self.authority.authorize_order(order, current_price=Decimal('55'))
        assert not auth.authorized
        assert "Insufficient position" in auth.reason

    def test_halt_allows_only_position_reducing_sells(self):
        """A halted system permits only sells covered by owned inventory."""
        self.tax_lots.acquire(
            security_id=self.sell_security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('1000')
        )
        self.authority.emergency_halt("test halt")
        buy = self._create_order_state(quantity=Decimal('10'))
        sell = self._create_order_state(side=OrderSide.SELL, quantity=Decimal('10'))
        auth_buy = self.authority.authorize_order(buy, current_price=Decimal('50'))
        auth_sell = self.authority.authorize_order(sell, current_price=Decimal('50'))
        assert not auth_buy.authorized
        assert auth_sell.authorized
        assert "halted" in auth_buy.reason.lower()

@pytest.mark.parametrize(
    "bad_price",
    [Decimal("NaN"), Decimal("Infinity"), Decimal("0"), 10.0],
)
def test_risk_authority_rejects_invalid_reference_price(bad_price):
    harness = TestRiskAuthority()
    harness.setup_method()
    order = harness._create_order_state(quantity=Decimal("1"))
    with pytest.raises(ValueError, match="current_price"):
        harness.authority.authorize_order(order, current_price=bad_price)


def test_risk_authority_rejects_invalid_market_marks_before_checks():
    harness = TestRiskAuthority()
    harness.setup_method()
    order = harness._create_order_state(quantity=Decimal("1"))
    with pytest.raises(ValueError, match="positive finite Decimals"):
        harness.authority.authorize_order(
            order,
            current_price=Decimal("10"),
            security_prices={uuid4(): Decimal("NaN")},
        )
