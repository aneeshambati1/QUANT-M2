"""Unit tests for performance metrics."""

import pytest
import numpy as np

from quant_next.evaluation.metrics import PerformanceMetrics


class TestPerformanceMetrics:
    """Test suite for PerformanceMetrics."""
    
    def test_total_return(self):
        """Test total return calculation."""
        returns = np.array([0.01, 0.02, -0.01, 0.03])
        total = PerformanceMetrics.total_return(returns)
        
        # (1.01)(1.02)(0.99)(1.03) - 1 ≈ 0.0507
        expected = (1.01 * 1.02 * 0.99 * 1.03) - 1
        assert abs(total - expected) < 1e-10
    
    def test_total_return_empty(self):
        """Test total return with empty array."""
        assert PerformanceMetrics.total_return(np.array([])) == 0.0
    
    def test_annualized_return(self):
        """Test annualized return calculation."""
        # 252 days of 0.04% daily return ≈ 10.5% annual
        daily_ret = 0.0004
        returns = np.full(252, daily_ret)
        
        ann = PerformanceMetrics.annualized_return(returns)
        expected = (1 + daily_ret) ** 252 - 1
        
        assert abs(ann - expected) < 0.001
    
    def test_volatility(self):
        """Test volatility calculation."""
        np.random.seed(42)
        returns = np.random.normal(0.001, 0.02, 252)
        
        vol = PerformanceMetrics.volatility(returns)
        
        # Should be approximately 0.02 * sqrt(252) ≈ 0.317
        assert 0.25 < vol < 0.40
    
    def test_sharpe_ratio(self):
        """Test Sharpe ratio calculation."""
        # Known returns with known Sharpe
        returns = np.array([0.01, 0.02, 0.01, 0.02, 0.01])
        
        sharpe = PerformanceMetrics.sharpe_ratio(returns, risk_free_rate=0.0)
        
        # Positive returns should give positive Sharpe
        assert sharpe > 0
    
    def test_sharpe_zero_volatility(self):
        """Test Sharpe with zero volatility."""
        returns = np.array([0.01, 0.01, 0.01])
        
        sharpe = PerformanceMetrics.sharpe_ratio(returns)
        
        # Constant positive returns → infinite or very high Sharpe
        # Implementation returns 0 for zero vol to avoid inf
        assert sharpe == 0.0 or sharpe > 10
    
    def test_max_drawdown(self):
        """Test maximum drawdown calculation."""
        # Create a series with known drawdown
        returns = np.array([0.10, 0.05, -0.20, -0.10, 0.15])
        
        max_dd, peak_idx, trough_idx = PerformanceMetrics.max_drawdown(returns)
        
        # Peak at index 1 (after two gains), trough at index 3
        assert max_dd > 0
        assert peak_idx < trough_idx
    
    def test_max_drawdown_no_drawdown(self):
        """Test max drawdown with monotonic gains."""
        returns = np.array([0.01, 0.02, 0.03, 0.04])
        
        max_dd, _, _ = PerformanceMetrics.max_drawdown(returns)
        
        assert max_dd == 0.0
    
    def test_sortino_ratio(self):
        """Test Sortino ratio calculation."""
        # Mix of positive and negative returns
        returns = np.array([0.02, -0.01, 0.03, -0.02, 0.04, -0.01])
        
        sortino = PerformanceMetrics.sortino_ratio(returns)
        
        # Should be finite and positive (net positive returns)
        assert sortino > 0
    
    def test_win_rate(self):
        """Test win rate calculation."""
        returns = np.array([0.01, -0.01, 0.02, -0.02, 0.03])
        
        win_rate = PerformanceMetrics.win_rate(returns)
        
        # 3 wins out of 5 = 60%
        assert abs(win_rate - 0.6) < 0.01
    
    def test_profit_factor(self):
        """Test profit factor calculation."""
        returns = np.array([0.02, -0.01, 0.03, -0.01])
        
        pf = PerformanceMetrics.profit_factor(returns)
        
        # Gains: 0.05, Losses: 0.02, PF = 2.5
        assert pf > 1.0
    
    def test_compute_all_metrics(self):
        """Test computing all metrics at once."""
        np.random.seed(42)
        returns = np.random.normal(0.0005, 0.015, 252)
        
        metrics = PerformanceMetrics.compute_all_metrics(returns)
        
        assert 'total_return' in metrics
        assert 'annualized_return' in metrics
        assert 'volatility' in metrics
        assert 'sharpe_ratio' in metrics
        assert 'sortino_ratio' in metrics
        assert 'max_drawdown' in metrics
        assert 'calmar_ratio' in metrics
        assert 'win_rate' in metrics
        assert 'profit_factor' in metrics
        assert 'num_periods' in metrics
        
        assert metrics['num_periods'] == 252
