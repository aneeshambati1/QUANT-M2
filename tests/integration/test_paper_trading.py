"""Integration tests for paper trading engine."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.paper.broker import PaperBrokerConfig
from quant_next.accounting.fee_schedule import (
    FeeBasis, FeeRate, FeeSchedule, FeeScheduleGrade, FeeSide,
)


class TestPaperTradingEngine:
    """Integration tests for PaperTradingEngine."""
    
    def test_full_trading_day(self):
        """Test a complete trading day cycle."""
        engine = PaperTradingEngine(initial_cash=Decimal('1000000'))
        security_id = uuid4()
        
        # Set market data
        engine.update_market_data(
            trade_date=date(2020, 1, 1),
            prices={security_id: Decimal('100')},
            volumes={security_id: 1000000}
        )
        
        # Submit order via callback
        def strategy(eng):
            eng.submit_order(security_id, 'buy', Decimal('100'), Decimal('100'))
        
        engine.set_strategy(strategy)
        
        # Process day
        result = engine.process_day()
        
        assert result.trade_date == date(2020, 1, 1)
        assert result.orders_submitted >= 1
    
    def test_multi_day_backtest(self):
        """Test multi-day backtest."""
        engine = PaperTradingEngine(initial_cash=Decimal('100000'))
        security_id = uuid4()
        
        # Generate simple price data
        prices = {}
        base_price = Decimal('100')
        start = date(2020, 1, 1)
        
        for i in range(20):
            d = start + timedelta(days=i)
            if d.weekday() < 5:  # Skip weekends
                prices[d] = base_price + Decimal(str(i))
        
        price_data = {security_id: prices}
        
        # Simple buy-and-hold strategy
        bought = False
        def strategy(eng):
            nonlocal bought
            if not bought:
                eng.submit_order(security_id, 'buy', Decimal('100'), Decimal('100'))
                bought = True
        
        engine.set_strategy(strategy)
        
        # Run backtest
        results = engine.run_backtest(
            start_date=date(2020, 1, 1),
            end_date=date(2020, 1, 31),
            price_data=price_data
        )
        
        assert len(results) > 0
        
        # Check performance summary
        summary = engine.get_performance_summary()
        assert 'trading_days' in summary
        assert summary['trading_days'] > 0
    
    def test_risk_authority_integration(self):
        """Test that risk authority blocks oversized orders."""
        engine = PaperTradingEngine(initial_cash=Decimal('10000'))
        security_id = uuid4()
        
        engine.update_market_data(
            trade_date=date(2020, 1, 1),
            prices={security_id: Decimal('100')}
        )
        
        # Try to buy way more than we can afford
        order_id = engine.submit_order(
            security_id=security_id,
            side='buy',
            quantity=Decimal('10000'),  # Needs 1M, have 10K
            price=Decimal('100')
        )
        
        # Should be rejected
        assert order_id is None
    
    def test_portfolio_state_validation(self):
        """Test portfolio state validation."""
        engine = PaperTradingEngine()
        
        errors = engine.validate_state()
        
        # Fresh engine should have no errors
        assert len(errors) == 0
    
    def test_state_save_and_inspect(self):
        """Test state saving for restart recovery."""
        import tempfile
        import os
        
        engine = PaperTradingEngine(initial_cash=Decimal('500000'))
        
        # Save state
        with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
            temp_path = f.name
        
        try:
            engine.save_state(temp_path)
            
            # Verify file exists
            assert os.path.exists(temp_path)
            
            # Verify content
            import json
            with open(temp_path) as f:
                state = json.load(f)
            
            assert 'saved_at' in state
            assert 'portfolio_summary' in state
        finally:
            os.unlink(temp_path)
    
    def test_reset_functionality(self):
        """Test engine reset."""
        engine = PaperTradingEngine(initial_cash=Decimal('100000'))
        security_id = uuid4()
        
        # Do some trading
        engine.update_market_data(
            trade_date=date(2020, 1, 1),
            prices={security_id: Decimal('100')}
        )
        engine.submit_order(security_id, 'buy', Decimal('10'), Decimal('100'))
        
        # Reset
        engine.reset()
        
        # Should be back to initial state
        state = engine.get_portfolio_state()
        assert state['portfolio_summary']['num_positions'] == 0


    
    def test_reconciled_fee_schedule_flows_through_fill_event_and_accounting(self):
        schedule = FeeSchedule(
            schedule_id="broker-reconciled-test-v1",
            exchange="NSE",
            product_type="cash_delivery",
            grade=FeeScheduleGrade.BROKER_RECONCILED,
            rates=(
                FeeRate(
                    "brokerage", FeeSide.BOTH, date(2020, 1, 1),
                    Decimal("0.0003"), FeeBasis.NOTIONAL_PERCENT,
                    "broker-contract-note-fixture",
                ),
                FeeRate(
                    "stt", FeeSide.BOTH, date(2020, 1, 1),
                    Decimal("0.001"), FeeBasis.NOTIONAL_PERCENT,
                    "primary-source-fixture",
                ),
            ),
            required_codes_buy=("brokerage", "stt"),
            required_codes_sell=("brokerage", "stt"),
        )
        config = PaperBrokerConfig(
            market_fill_probability=Decimal("1"),
            partial_fill_probability=Decimal("0"),
            random_seed=17,
            fee_schedule=schedule,
            require_reconciled_fee_schedule=True,
            minimum_fee_schedule_grade=FeeScheduleGrade.BROKER_RECONCILED,
        )
        engine = PaperTradingEngine(
            initial_cash=Decimal("1000000"),
            broker_config=config,
        )
        security_id = uuid4()

        engine.update_market_data(
            trade_date=date(2024, 6, 3),
            prices={security_id: Decimal("100")},
            volumes={security_id: 500000},
            volatilities={security_id: Decimal("0.02")},
            exchanges={security_id: "NSE"},
        )
        order_id = engine.submit_order(
            security_id,
            "buy",
            Decimal("10"),
            Decimal("100"),
            order_type="market",
        )
        assert order_id is not None
        same_session = engine.process_day()
        assert same_session.orders_filled == 0

        engine.update_market_data(
            trade_date=date(2024, 6, 4),
            prices={security_id: Decimal("100")},
            volumes={security_id: 500000},
            volatilities={security_id: Decimal("0.02")},
            exchanges={security_id: "NSE"},
        )
        next_session = engine.process_day()
        assert next_session.orders_filled == 1

        fills = [
            event for event in engine.portfolio.event_store.get_all_events()
            if event.event_type.value == "fill_received"
        ]
        assert len(fills) == 1
        fill = fills[0]
        assert fill.timestamp.date() == date(2024, 6, 4)
        assert fill.timestamp.hour == 15 and fill.timestamp.minute == 30
        assert fill.timestamp.utcoffset().total_seconds() == 19800
        assert fill.metadata["execution_timestamp_basis"] == "daily_bar_eod_proxy"
        assert fill.metadata["fee_model"] == "effective_dated_schedule"
        breakdown = fill.metadata["fee_breakdown"]
        assert breakdown["trade_date"] == "2024-06-04"
        assert breakdown["schedule_grade"] == "broker_reconciled"
        assert Decimal(breakdown["total"]) == fill.fees
        assert engine.portfolio.tax_lots.get_lots_for_security(security_id)[0].acquisition_date == date(2024, 6, 4)
        assert engine.portfolio.reconcile_accounting() == []

    def test_orders_fill_only_from_next_supplied_session(self):
        """A submitted order is not filled using the same session's signal bar."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1'),
            partial_fill_probability=Decimal('0'),
            random_seed=7
        )
        engine = PaperTradingEngine(
            initial_cash=Decimal('1000000'),
            broker_config=config
        )
        security_id = uuid4()

        engine.update_market_data(
            trade_date=date(2024, 1, 2),
            prices={security_id: Decimal('100')},
            volumes={security_id: 500000},
            volatilities={security_id: Decimal('0.02')}
        )
        order_id = engine.submit_order(
            security_id, 'buy', Decimal('100'), Decimal('100'),
            order_type='market'
        )
        assert order_id is not None

        same_session = engine.process_day()
        assert same_session.orders_filled == 0
        assert engine.portfolio.tax_lots.get_total_position(security_id) == Decimal('0')

        engine.update_market_data(
            trade_date=date(2024, 1, 3),
            prices={security_id: Decimal('101')},
            volumes={security_id: 500000},
            volatilities={security_id: Decimal('0.02')}
        )
        next_session = engine.process_day()
        assert next_session.orders_filled == 1
        assert engine.portfolio.tax_lots.get_total_position(security_id) == Decimal('100')

    def test_missing_liquidity_inputs_do_not_receive_fabricated_defaults(self):
        """No volume or volatility means no simulated fill."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1'),
            partial_fill_probability=Decimal('0'),
            random_seed=7
        )
        engine = PaperTradingEngine(
            initial_cash=Decimal('1000000'),
            broker_config=config
        )
        security_id = uuid4()

        engine.update_market_data(
            trade_date=date(2024, 1, 2),
            prices={security_id: Decimal('100')},
            volumes={security_id: 500000},
            volatilities={security_id: Decimal('0.02')}
        )
        order_id = engine.submit_order(
            security_id, 'buy', Decimal('100'), Decimal('100'),
            order_type='market'
        )
        assert order_id is not None
        engine.process_day()  # same-session order remains open

        engine.update_market_data(
            trade_date=date(2024, 1, 3),
            prices={security_id: Decimal('101')}
        )
        result = engine.process_day()
        assert result.orders_filled == 0
        assert engine.portfolio.tax_lots.get_total_position(security_id) == Decimal('0')
