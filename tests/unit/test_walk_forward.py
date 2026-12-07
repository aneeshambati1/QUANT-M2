"""Unit tests for walk-forward validation."""

import pytest
from datetime import date, timedelta
import numpy as np
import pandas as pd

from quant_next.evaluation.walk_forward import WalkForwardValidator, WalkForwardSplit
from quant_next.evaluation.purging import PurgingEngine, DependenceEstimator


class TestWalkForwardValidator:
    """Test suite for WalkForwardValidator."""
    
    def _generate_trading_dates(self, start: date, num_days: int) -> list:
        """Generate list of trading dates (skip weekends)."""
        dates = []
        current = start
        while len(dates) < num_days:
            if current.weekday() < 5:  # Mon-Fri
                dates.append(current)
            current += timedelta(days=1)
        return dates
    
    def test_generate_splits_basic(self):
        """Test basic split generation."""
        dates = self._generate_trading_dates(date(2020, 1, 1), 500)
        
        validator = WalkForwardValidator(
            train_days=252,
            test_days=63,
            step_days=21,
            embargo_days=5
        )
        
        splits = validator.generate_splits(dates)
        
        assert len(splits) > 0
        
        # Verify split structure
        for split in splits:
            assert split.train_start < split.train_end
            assert split.train_end < split.test_start
            assert split.test_start < split.test_end
    
    def test_embargo_gap_exists(self):
        """Test that embargo gap exists between train and test."""
        dates = self._generate_trading_dates(date(2020, 1, 1), 500)
        
        validator = WalkForwardValidator(
            train_days=100,
            test_days=20,
            step_days=10,
            embargo_days=5
        )
        
        splits = validator.generate_splits(dates)
        
        for split in splits:
            # There should be a gap between train_end and test_start
            assert split.test_start > split.train_end
    
    def test_expanding_vs_rolling_window(self):
        """Test expanding vs rolling window behavior."""
        dates = self._generate_trading_dates(date(2020, 1, 1), 500)
        
        # Expanding window
        validator_exp = WalkForwardValidator(
            train_days=100, test_days=20, step_days=20,
            expanding_window=True
        )
        splits_exp = validator_exp.generate_splits(dates)
        
        # Rolling window
        validator_roll = WalkForwardValidator(
            train_days=100, test_days=20, step_days=20,
            expanding_window=False
        )
        splits_roll = validator_roll.generate_splits(dates)
        
        # Expanding: train_start should always be first date
        for split in splits_exp:
            assert split.train_start == dates[0]
        
        # Rolling: train_start should advance
        if len(splits_roll) > 1:
            assert splits_roll[1].train_start > splits_roll[0].train_start
    
    def test_run_validation(self):
        """Test running validation on return series."""
        dates = self._generate_trading_dates(date(2020, 1, 1), 400)
        
        # Generate synthetic returns
        np.random.seed(42)
        returns = np.random.normal(0.0005, 0.015, len(dates))
        returns_series = pd.Series(returns, index=dates)
        
        validator = WalkForwardValidator(
            train_days=200,
            test_days=50,
            step_days=25,
            embargo_days=3
        )
        
        results = validator.run_validation(returns_series)
        
        assert len(results) > 0
        
        for result in results:
            assert len(result.train_returns) > 0
            assert len(result.test_returns) > 0
            assert 'sharpe_ratio' in result.test_metrics
    
    def test_summarize_results(self):
        """Test results summarization."""
        dates = self._generate_trading_dates(date(2020, 1, 1), 400)
        
        np.random.seed(42)
        returns = np.random.normal(0.0005, 0.015, len(dates))
        returns_series = pd.Series(returns, index=dates)
        
        validator = WalkForwardValidator(
            train_days=200, test_days=50, step_days=50
        )
        
        results = validator.run_validation(returns_series)
        summary = validator.summarize_results(results)
        
        assert 'num_splits' in summary
        assert 'oos_sharpe' in summary
        assert 'oos_return' in summary
        assert 'consistency' in summary


class TestPurgingEngine:
    """Test suite for PurgingEngine."""
    
    def test_compute_purge_set(self):
        """Test purge set computation."""
        train_dates = [date(2020, 1, i) for i in range(1, 31)]
        test_start = date(2020, 2, 1)
        label_horizon = 5
        
        purge_set = PurgingEngine.compute_purge_set(
            train_dates, test_start, label_horizon
        )
        
        # Dates within 5 days of test_start should be purged
        assert len(purge_set) > 0
        assert all(d < test_start for d in purge_set)
    
    def test_validate_no_overlap(self):
        """Test overlap validation."""
        train = {date(2020, 1, i) for i in range(1, 20)}
        test = {date(2020, 1, i) for i in range(25, 30)}
        purge = {date(2020, 1, i) for i in range(18, 20)}
        
        assert PurgingEngine.validate_no_overlap(train, test, purge)
        
        # Overlapping train/test should fail
        bad_test = {date(2020, 1, 15)}
        assert not PurgingEngine.validate_no_overlap(train, bad_test, purge)


class TestDependenceEstimator:
    """Test suite for DependenceEstimator."""
    
    def test_estimate_autocorrelation(self):
        """Test autocorrelation estimation."""
        np.random.seed(42)
        returns = np.random.normal(0, 0.01, 100)
        
        acf = DependenceEstimator.estimate_autocorrelation(returns, max_lag=5)
        
        assert len(acf) == 6  # Lags 0-5
        assert acf[0] == 1.0  # Lag 0 always 1
        
        # Random data should have low autocorrelation
        for lag_corr in acf[1:]:
            assert abs(lag_corr) < 0.3
    
    def test_estimate_effective_sample_size(self):
        """Test effective sample size estimation."""
        np.random.seed(42)
        
        # Independent data
        independent = np.random.normal(0, 0.01, 100)
        n_eff_ind = DependenceEstimator.estimate_effective_sample_size(independent)
        
        # Highly autocorrelated data
        autocorr = np.cumsum(np.random.normal(0, 0.01, 100))
        n_eff_auto = DependenceEstimator.estimate_effective_sample_size(autocorr)
        
        # Independent should have higher effective sample size
        assert n_eff_ind > n_eff_auto
