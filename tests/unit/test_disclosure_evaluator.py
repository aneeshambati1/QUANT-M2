"""Unit tests for disclosure flow evaluator."""

import pytest
from datetime import date
from decimal import Decimal
import numpy as np
import pandas as pd

from quant_next.discovery.disclosure_evaluator import DisclosureFlowEvaluator
from quant_next.discovery.disclosure_flow import DisclosureFlowFamily
from quant_next.discovery.test_fixtures import (
    create_synthetic_universe, create_synthetic_earnings,
    create_synthetic_orders, create_test_market_data,
    create_test_fundamental_data
)


class TestDisclosureFlowEvaluator:
    
    def setup_method(self):
        self.evaluator = DisclosureFlowEvaluator()
        self.universe, self.price_data = create_synthetic_universe(
            num_securities=10, num_days=500, seed=123
        )
    
    def test_signals_to_return_series(self):
        """Test conversion of signals to return series."""
        family = DisclosureFlowFamily()
        earnings = create_synthetic_earnings(self.universe, num_events=20, seed=99)
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data(earnings, [])
        
        signals = family.scan(
            scan_date=date(2021, 6, 30),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        returns = self.evaluator.signals_to_return_series(
            signals, self.price_data, cost_bps=50.0
        )
        
        assert isinstance(returns, pd.Series)
        assert len(returns) > 0
    
    def test_empty_signals_returns_empty_series(self):
        """Test that empty signals produce empty return series."""
        returns = self.evaluator.signals_to_return_series(
            [], self.price_data
        )
        assert len(returns) == 0
    
    def test_evaluate_runs_without_error(self):
        """Test that full evaluation completes without error."""
        family = DisclosureFlowFamily()
        earnings = create_synthetic_earnings(self.universe, num_events=30, seed=77)
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data(earnings, [])
        
        signals = family.scan(
            scan_date=date(2021, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        # Create simple benchmark
        benchmark_prices = list(self.price_data.values())[0]
        
        result = self.evaluator.evaluate(
            signals=signals,
            price_data=self.price_data,
            benchmark_prices=benchmark_prices,
            train_days=200,
            test_days=50,
            step_days=25,
            cost_bps=50.0
        )
        
        assert 'family' in result
        assert 'total_signals' in result
        assert 'strategy_metrics' in result
        assert 'benchmark_metrics' in result
        assert 'walk_forward_summary' in result
        assert 'comparison' in result
    
    def test_parameters_recorded_in_results(self):
        """Test that evaluation parameters are recorded."""
        family = DisclosureFlowFamily()
        earnings = create_synthetic_earnings(self.universe, num_events=10, seed=55)
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data(earnings, [])
        
        signals = family.scan(
            scan_date=date(2021, 6, 30),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        benchmark_prices = list(self.price_data.values())[0]
        
        result = self.evaluator.evaluate(
            signals=signals,
            price_data=self.price_data,
            benchmark_prices=benchmark_prices,
            train_days=200,
            test_days=50,
            step_days=25,
            cost_bps=75.0
        )
        
        params = result['parameters']
        assert params['cost_bps'] == 75.0
        assert params['holding_period_days'] == 20
        assert params['train_days'] == 200
