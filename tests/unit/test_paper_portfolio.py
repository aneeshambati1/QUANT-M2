"""Unit tests for paper portfolio."""

import pytest
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from quant_next.paper.portfolio import PaperPortfolio


class TestPaperPortfolio:
    """Test suite for PaperPortfolio."""
    
    def test_current_paper_nav_passes_explicit_session_position_quantities(self):
        portfolio = PaperPortfolio(initial_cash=Decimal("10000"))
        security_id = uuid4()
        today = date.today()
        portfolio.tax_lots.acquire(
            security_id=security_id,
            acquisition_date=today,
            price=Decimal("100"),
            quantity=Decimal("10"),
            reference_id="current-paper-nav-fixture",
        )
        portfolio.update_market_prices(
            {security_id: Decimal("110")},
            valuation_date=today,
        )

        assert portfolio.current_nav == Decimal("11100")

    def test_current_nav_never_falls_back_to_cash_when_valuation_fails(self, monkeypatch):
        portfolio = PaperPortfolio(initial_cash=Decimal("10000"))

        def fail_valuation(*args, **kwargs):
            raise RuntimeError("synthetic valuation failure")

        monkeypatch.setattr(portfolio.nav_calculator, "calculate_nav", fail_valuation)

        assert portfolio.current_nav == Decimal("0")

    def test_valuation_marks_cannot_move_backwards_in_time(self):
        portfolio = PaperPortfolio()
        portfolio.update_market_prices({}, date(2026, 1, 2))
        with pytest.raises(ValueError, match="cannot move backwards"):
            portfolio.update_market_prices({}, date(2026, 1, 1))
        with pytest.raises(TypeError, match="datetime.date"):
            portfolio.update_market_prices({}, datetime(2026, 1, 3))

    def test_initialization(self):
        """Test portfolio initialization."""
        portfolio = PaperPortfolio(initial_cash=Decimal('500000'))
        
        assert portfolio.available_cash == Decimal('500000')
        assert portfolio.current_drawdown == Decimal('0')
    
    def test_submit_buy_order(self):
        """Test submitting a buy order."""
        portfolio = PaperPortfolio()
        security_id = uuid4()
        
        order_id = portfolio.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        
        assert order_id is not None
    
    def test_order_rejection_on_insufficient_cash(self):
        """Test order rejection when insufficient cash."""
        portfolio = PaperPortfolio(initial_cash=Decimal('1000'))
        security_id = uuid4()
        
        # Try to buy more than we can afford
        order_id = portfolio.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('1000'),
            price=Decimal('100')  # Needs 100,000
        )
        
        # Should be rejected by risk authority
        assert order_id is None
    
    def test_record_fill_updates_position(self):
        """Test that recording a fill creates a position."""
        portfolio = PaperPortfolio()
        security_id = uuid4()
        
        # Submit and authorize order
        order_id = portfolio.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        
        assert order_id is not None
        
        # Record fill
        success = portfolio.record_fill(
            order_id=order_id,
            fill_quantity=Decimal('100'),
            fill_price=Decimal('50'),
            fees=Decimal('25')
        )
        
        assert success
        
        # Check position exists
        positions = portfolio.get_positions()
        assert security_id in positions
        assert positions[security_id]['quantity'] == Decimal('100')
    
    def test_take_snapshot(self):
        """Test taking a portfolio snapshot."""
        portfolio = PaperPortfolio()
        security_id = uuid4()
        
        # Create a position
        order_id = portfolio.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        portfolio.record_fill(order_id, Decimal('100'), Decimal('50'))
        
        # Take snapshot
        prices = {security_id: Decimal('55')}
        snapshot = portfolio.take_snapshot(prices, date(2020, 1, 1))
        
        assert snapshot.nav > 0
        assert snapshot.num_positions == 1
    
    def test_validate_integrity(self):
        """Test portfolio integrity validation."""
        portfolio = PaperPortfolio()
        
        errors = portfolio.validate_integrity()
        
        # Fresh portfolio should have no errors
        assert len(errors) == 0
    
    def test_get_summary(self):
        """Test portfolio summary."""
        portfolio = PaperPortfolio(initial_cash=Decimal('100000'))
        
        summary = portfolio.get_summary()
        
        assert 'nav' in summary
        assert 'cash_settled' in summary
        assert 'num_positions' in summary
        assert summary['num_positions'] == 0


    def test_risk_clip_recreates_order_at_approved_quantity(self):
        """A clipped request must never leave the original quantity executable."""
        from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity

        portfolio = PaperPortfolio(initial_cash=Decimal('1000000'))
        security_id = uuid4()
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.01'),
            severity=LimitSeverity.SOFT,
            scope='security'
        )
        portfolio.risk_authority._limits = {limit.limit_id: limit}

        order_id = portfolio.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('1000'),
            price=Decimal('100')
        )

        assert order_id is not None
        state = portfolio.order_manager.get_order(order_id)
        assert state.original_quantity == Decimal('99')
        assert state.status.value == 'submitted'
        assert len(portfolio.order_manager.get_active_orders()) == 1

        # The old, unapproved request has no executable state or authorization.
        assert portfolio.record_fill(order_id, Decimal('1000'), Decimal('100')) is False
        assert portfolio.tax_lots.get_total_position(security_id) == Decimal('0')

        assert portfolio.record_fill(order_id, Decimal('99'), Decimal('100')) is True
        assert portfolio.tax_lots.get_total_position(security_id) == Decimal('99')

    def test_pending_buy_orders_are_included_in_position_risk(self):
        """Multiple active buys must compete for the same per-security limit."""
        from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity

        portfolio = PaperPortfolio(initial_cash=Decimal('1000000'))
        security_id = uuid4()
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.05'),
            severity=LimitSeverity.HARD,
            scope='security'
        )
        portfolio.risk_authority._limits = {limit.limit_id: limit}

        first = portfolio.submit_order(
            security_id=security_id, side='buy',
            quantity=Decimal('300'), price=Decimal('100')
        )
        assert first is not None

        second = portfolio.submit_order(
            security_id=security_id, side='buy',
            quantity=Decimal('300'), price=Decimal('100')
        )
        assert second is None
        assert len(portfolio.order_manager.get_active_orders()) == 1


    def test_pending_sell_orders_reserve_owned_shares(self):
        """Active sell orders must not collectively exceed the owned position."""
        portfolio = PaperPortfolio(initial_cash=Decimal('100000'))
        security_id = uuid4()
        portfolio.tax_lots.acquire(
            security_id=security_id,
            acquisition_date=date.today(),
            price=Decimal('50'),
            quantity=Decimal('100'),
        )

        first = portfolio.submit_order(
            security_id=security_id,
            side='sell',
            quantity=Decimal('70'),
            price=Decimal('50'),
        )
        assert first is not None

        # Although 50 shares are owned, only 30 remain unreserved by the
        # already-submitted 70-share sell.
        second = portfolio.submit_order(
            security_id=security_id,
            side='sell',
            quantity=Decimal('50'),
            price=Decimal('50'),
        )
        assert second is None
        active_sells = [
            order for order in portfolio.order_manager.get_active_orders(security_id)
            if order.side.value == 'sell'
        ]
        assert len(active_sells) == 1
        assert active_sells[0].remaining_quantity == Decimal('70')
        assert portfolio.tax_lots.get_total_position(security_id) == Decimal('100')

    def test_fill_revalidates_risk_after_order_submission(self):
        """A later limit tightening cancels a previously approved order."""
        from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity

        portfolio = PaperPortfolio(initial_cash=Decimal('1000000'))
        security_id = uuid4()
        order_id = portfolio.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('100'),
            price=Decimal('100')
        )
        assert order_id is not None

        tight = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.005'),
            severity=LimitSeverity.HARD,
            scope='security'
        )
        portfolio.risk_authority._limits = {tight.limit_id: tight}

        assert portfolio.record_fill(order_id, Decimal('100'), Decimal('100')) is False
        state = portfolio.order_manager.get_order(order_id)
        assert state.status.value == 'cancelled'
        assert portfolio.tax_lots.get_total_position(security_id) == Decimal('0')

@pytest.mark.parametrize(
    "quantity,price",
    [
        (Decimal("NaN"), Decimal("10")),
        (Decimal("Infinity"), Decimal("10")),
        (Decimal("1"), Decimal("NaN")),
        (Decimal("1"), Decimal("Infinity")),
        (1.0, Decimal("10")),
        (Decimal("1"), 10.0),
    ],
)
def test_invalid_order_decimals_are_rejected_before_event_creation(quantity, price):
    portfolio = PaperPortfolio()
    with pytest.raises(ValueError):
        portfolio.submit_order(
            security_id=uuid4(), side="buy", quantity=quantity, price=price
        )
    assert portfolio.event_store.get_all_events() == []


def test_invalid_valuation_marks_are_rejected_before_order_creation():
    portfolio = PaperPortfolio()
    with pytest.raises(ValueError, match="positive finite Decimals"):
        portfolio.submit_order(
            security_id=uuid4(),
            side="buy",
            quantity=Decimal("1"),
            price=Decimal("10"),
            security_prices={uuid4(): Decimal("Infinity")},
        )
    assert portfolio.event_store.get_all_events() == []


def test_non_uuid_security_id_is_rejected_before_order_creation():
    portfolio = PaperPortfolio()
    with pytest.raises(TypeError, match="canonical instrument UUID"):
        portfolio.submit_order(
            security_id="RELIANCE",
            side="buy",
            quantity=Decimal("1"),
            price=Decimal("10"),
        )
    assert portfolio.event_store.get_all_events() == []

@pytest.mark.parametrize(
    "fill_quantity,fill_price,fees",
    [
        (Decimal("NaN"), Decimal("10"), Decimal("0")),
        (Decimal("1"), Decimal("Infinity"), Decimal("0")),
        (Decimal("1"), Decimal("10"), Decimal("-1")),
        (1.0, Decimal("10"), Decimal("0")),
        (Decimal("1"), 10.0, Decimal("0")),
        (Decimal("1"), Decimal("10"), Decimal("NaN")),
    ],
)
def test_invalid_fill_facts_are_rejected_before_event_creation(
    fill_quantity, fill_price, fees
):
    portfolio = PaperPortfolio()
    order_id = portfolio.submit_order(
        security_id=uuid4(),
        side="buy",
        quantity=Decimal("10"),
        price=Decimal("10"),
    )
    assert order_id is not None
    event_count = len(portfolio.event_store.get_all_events())

    with pytest.raises(ValueError):
        portfolio.record_fill(
            order_id=order_id,
            fill_quantity=fill_quantity,
            fill_price=fill_price,
            fees=fees,
        )

    assert len(portfolio.event_store.get_all_events()) == event_count
    assert portfolio.order_manager.get_order(order_id).filled_quantity == Decimal("0")

def test_live_paper_order_uses_current_timestamp_and_accepts_current_fill():
    from zoneinfo import ZoneInfo

    portfolio = PaperPortfolio()
    before = datetime.now(ZoneInfo("Asia/Kolkata"))
    order_id = portfolio.submit_order(
        security_id=uuid4(),
        side="buy",
        quantity=Decimal("1"),
        price=Decimal("10"),
    )
    after = datetime.now(ZoneInfo("Asia/Kolkata"))

    assert order_id is not None
    state = portfolio.order_manager.get_order(order_id)
    assert before - timedelta(seconds=1) <= state.updated_at <= after + timedelta(seconds=1)
    assert portfolio.record_fill(order_id, Decimal("1"), Decimal("10")) is True


def test_paper_order_event_timestamps_follow_session_lifecycle_order():
    from datetime import date, timedelta
    from zoneinfo import ZoneInfo

    portfolio = PaperPortfolio()
    order_id = portfolio.submit_order(
        security_id=uuid4(),
        side="buy",
        quantity=Decimal("1"),
        price=Decimal("10"),
        as_of=date(2026, 12, 17),
    )
    assert order_id is not None
    state = portfolio.order_manager.get_order(order_id)
    expected_submission = datetime.combine(
        date(2026, 12, 17),
        datetime.min.time().replace(hour=15, minute=30),
        tzinfo=ZoneInfo("Asia/Kolkata"),
    )
    assert state.created_at == expected_submission - timedelta(microseconds=1)
    assert state.updated_at == expected_submission
    assert state.created_at < state.updated_at

def test_future_session_risk_rejection_uses_session_lifecycle_timestamp():
    from datetime import date
    from zoneinfo import ZoneInfo

    portfolio = PaperPortfolio(initial_cash=Decimal("1000"))
    order_id = portfolio.submit_order(
        security_id=uuid4(),
        side="buy",
        quantity=Decimal("100"),
        price=Decimal("100"),
        as_of=date(2026, 12, 18),
    )
    assert order_id is None
    rejected = [
        event for event in portfolio.event_store.get_all_events()
        if event.event_type.value == "order_rejected"
    ]
    assert len(rejected) == 1
    assert rejected[0].timestamp == datetime(
        2026, 12, 18, 15, 30, tzinfo=ZoneInfo("Asia/Kolkata")
    )
