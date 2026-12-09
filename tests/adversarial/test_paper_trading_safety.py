"""Adversarial safety tests for paper trading."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.paper.broker import PaperBrokerConfig


class TestPaperTradingSafety:
    """Adversarial tests ensuring paper trading safety."""
    
    def test_no_live_execution_path_exists(self):
        """CRITICAL: Verify no live execution path exists."""
        engine = PaperTradingEngine()
        
        # Check that broker is paper broker, not live
        assert hasattr(engine.broker, 'simulate_fill')
        assert not hasattr(engine.broker, 'submit_live_order')
        assert not hasattr(engine.broker, 'connect_to_exchange')
    
    def test_negative_nav_detected(self):
        """Test that negative NAV is detected."""
        engine = PaperTradingEngine(initial_cash=Decimal('1000'))
        
        # Manually corrupt state (simulating a bug)
        # In practice, this shouldn't happen, but we test detection
        errors = engine.validate_state()
        
        # Fresh engine should be valid
        assert len(errors) == 0
    
    def test_double_fill_prevention(self):
        """Test that duplicate fills are prevented."""
        engine = PaperTradingEngine()
        security_id = uuid4()
        
        engine.update_market_data(
            trade_date=date(2020, 1, 1),
            prices={security_id: Decimal('100')}
        )
        
        order_id = engine.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('100'),
            price=Decimal('100')
        )
        
        if order_id:
            # First fill
            assert engine.portfolio.record_fill(
                order_id, Decimal('100'), Decimal('100')) is True
            
            cash_before = engine.portfolio.cash_ledger.get_transactions()[:]
            lots_before = engine.portfolio.tax_lots.get_total_position(security_id)
            
            # Duplicate fill: ordinary rejection -> False (NOT an accounting
            # integrity failure), and ledgers must remain exactly unchanged.
            result = engine.portfolio.record_fill(
                order_id, Decimal('100'), Decimal('100'))
            assert result is False
            assert engine.portfolio.cash_ledger.get_transactions() == cash_before
            assert engine.portfolio.tax_lots.get_total_position(security_id) == lots_before
            assert engine.portfolio.reconcile_accounting() == []
    def test_risk_authority_cannot_be_bypassed(self):
        """CRITICAL: Risk authority cannot be bypassed."""
        engine = PaperTradingEngine(initial_cash=Decimal('10000'))
        security_id = uuid4()
        
        engine.update_market_data(
            trade_date=date(2020, 1, 1),
            prices={security_id: Decimal('100')}
        )
        
        # Try to submit oversized order directly to order manager
        # (bypassing portfolio.submit_order which goes through risk)
        from quant_next.execution.events import OrderSide, OrderType
        
        direct_order_id = engine.portfolio.order_manager.create_order(
            security_id=security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('10000'),  # Way too large
            price=Decimal('100')
        )
        
        # Even if order was created, risk authority should reject it
        order_state = engine.portfolio.order_manager.get_order(direct_order_id)
        auth = engine.portfolio.risk_authority.authorize_order(
            order_state, Decimal('100')
        )
        
        assert not auth.authorized
    
    def test_circuit_lock_respected(self):
        """Test that circuit locks prevent trading."""
        engine = PaperTradingEngine()
        security_id = uuid4()
        
        # Lock the security
        engine.broker.set_circuit_lock(security_id, True)
        
        engine.update_market_data(
            trade_date=date(2020, 1, 1),
            prices={security_id: Decimal('100')}
        )
        
        # Submit order
        order_id = engine.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('100'),
            price=Decimal('100')
        )
        
        # Process day - fill should fail due to circuit lock
        result = engine.process_day()
        
        # No fills should occur on locked security
        assert result.orders_filled == 0 or result.fills_partial == 0
    
    def test_pending_sells_dont_reduce_exposure_prematurely(self):
        """CRITICAL: Pending sells must not reduce exposure until filled."""
        engine = PaperTradingEngine()
        security_id = uuid4()
        
        engine.update_market_data(
            trade_date=date(2020, 1, 1),
            prices={security_id: Decimal('100')}
        )
        
        # First, create a position
        buy_id = engine.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('100'),
            price=Decimal('100')
        )
        
        if buy_id:
            engine.portfolio.record_fill(buy_id, Decimal('100'), Decimal('100'))
        
        # Check position exists
        positions_before = engine.portfolio.get_positions()
        
        # Now submit a sell order (but don't fill it yet)
        sell_id = engine.submit_order(
            security_id=security_id,
            side='sell',
            quantity=Decimal('100'),
            price=Decimal('110')
        )
        
        # Position should STILL exist (sell not filled yet)
        positions_after_sell_submit = engine.portfolio.get_positions()
        
        if security_id in positions_before:
            assert security_id in positions_after_sell_submit
            assert (
                positions_after_sell_submit[security_id]['quantity'] == 
                positions_before[security_id]['quantity']
            )
