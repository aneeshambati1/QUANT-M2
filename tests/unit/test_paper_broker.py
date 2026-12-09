"""Unit tests for paper broker."""

import pytest
from decimal import Decimal
from uuid import uuid4

from quant_next.paper.broker import PaperBroker, PaperBrokerConfig
from quant_next.execution.events import OrderSide, OrderType


class TestPaperBroker:
    """Test suite for PaperBroker."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.broker = PaperBroker()
        self.security_id = uuid4()
    
    def test_market_order_fills(self):
        """Test that market orders fill at high probability."""
        config = PaperBrokerConfig(market_fill_probability=Decimal('1.0'))
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['filled'] is True
        assert result['fill_quantity'] == Decimal('100')
        assert result['fill_price'] > 0
    
    def test_fill_price_differs_from_reference(self):
        """Test that fill price includes spread/impact/slippage."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('0'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['filled'] is True
        # Buy should pay above reference (spread + impact + slippage)
        assert result['fill_price'] != Decimal('100')
    
    def test_fees_calculated(self):
        """Test that fees are calculated correctly."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('0'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['fees'] > 0
        # Fees should be brokerage + STT + other charges
        notional = result['fill_quantity'] * result['fill_price']
        expected_min = notional * Decimal('0.001')  # At least STT
        assert result['fees'] >= expected_min
    
    def test_partial_fills_possible(self):
        """Test that partial fills can occur."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('1.0'),  # Always partial
            min_partial_fill_ratio=Decimal('0.5'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['filled'] is True
        assert result['is_partial'] is True
        assert result['fill_quantity'] < Decimal('100')
        assert result['fill_quantity'] >= Decimal('50')
    
    def test_fill_statistics(self):
        """Test fill statistics tracking."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('0'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        # Run several fills
        for _ in range(5):
            broker.simulate_fill(
                security_id=self.security_id,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Decimal('100'),
                limit_price=None,
                reference_price=Decimal('100'),
                daily_volume=1000000,
                volatility=Decimal('0.02')
            )
        
        stats = broker.get_fill_statistics()
        assert stats['total_attempts'] == 5
        assert stats['total_fills'] == 5
        assert stats['fill_rate'] == 1.0
    
    def test_reproducibility_with_seed(self):
        """Test that same seed produces same results."""
        config1 = PaperBrokerConfig(random_seed=123)
        config2 = PaperBrokerConfig(random_seed=123)
        
        broker1 = PaperBroker(config=config1)
        broker2 = PaperBroker(config=config2)
        
        kwargs = dict(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        result1 = broker1.simulate_fill(**kwargs)
        result2 = broker2.simulate_fill(**kwargs)
        
        assert result1['filled'] == result2['filled']
        if result1['filled']:
            assert result1['fill_price'] == result2['fill_price']
            assert result1['fill_quantity'] == result2['fill_quantity']
            assert result1['fees'] == result2['fees']
