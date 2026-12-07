"""Unit tests for paper portfolio."""

import pytest
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.paper.portfolio import PaperPortfolio


class TestPaperPortfolio:
    """Test suite for PaperPortfolio."""
    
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
