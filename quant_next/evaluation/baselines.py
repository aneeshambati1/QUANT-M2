"""Baseline strategies for comparison."""

from typing import Dict, Optional, List
from decimal import Decimal
import numpy as np
import pandas as pd
import logging

from quant_next.evaluation.metrics import PerformanceMetrics

logger = logging.getLogger(__name__)


class BaselineStrategy:
    """Base class for baseline strategies."""
    
    def __init__(self, name: str):
        self.name = name
    
    def generate_returns(self, prices: pd.Series, **kwargs) -> pd.Series:
        """Generate returns for this baseline.
        
        Args:
            prices: Price series indexed by date
            
        Returns:
            Return series
        """
        raise NotImplementedError


class BuyAndHoldBaseline(BaselineStrategy):
    """Simple buy-and-hold benchmark."""
    
    def __init__(self):
        super().__init__("Buy and Hold")
    
    def generate_returns(self, prices: pd.Series, **kwargs) -> pd.Series:
        """Generate buy-and-hold returns."""
        return prices.pct_change().dropna()


class CashBaseline(BaselineStrategy):
    """Cash/risk-free rate benchmark."""
    
    def __init__(self, annual_rate: float = 0.06):
        super().__init__(f"Cash ({annual_rate:.1%} annual)")
        self.annual_rate = annual_rate
        self.daily_rate = (1 + annual_rate) ** (1/252) - 1
    
    def generate_returns(self, prices: pd.Series, **kwargs) -> pd.Series:
        """Generate cash returns (constant daily rate)."""
        dates = prices.index
        returns = pd.Series(self.daily_rate, index=dates)
        return returns


class MomentumBaseline(BaselineStrategy):
    """Simple momentum baseline (zero-complexity)."""
    
    def __init__(self, lookback_days: int = 252, holding_days: int = 21):
        super().__init__(f"Momentum ({lookback_days}d lookback)")
        self.lookback_days = lookback_days
        self.holding_days = holding_days
    
    def generate_returns(self, prices: pd.Series, **kwargs) -> pd.Series:
        """Generate momentum returns.
        
        Simple long-only momentum: go long if price > price N days ago.
        """
        returns = prices.pct_change()
        signal = prices > prices.shift(self.lookback_days)
        
        # Position: 1 if signal true, 0 otherwise
        position = signal.astype(float).shift(1)  # Trade on next day
        
        strategy_returns = position * returns
        return strategy_returns.dropna()


class ZeroComplexityBenchmark:
    """Zero-Complexity Benchmark for promotion gating.
    
    This benchmark represents the simplest reasonable strategy.
    Any proposed mechanism must beat this benchmark to justify
    its complexity.
    
    The ZCB is defined BEFORE seeing any mechanism results to
    prevent benchmark hacking.
    """
    
    def __init__(self, prices: pd.Series, risk_free_rate: float = 0.06):
        self.prices = prices
        self.risk_free_rate = risk_free_rate
        
        # Pre-compute all baselines
        self._baselines = {
            'cash': CashBaseline(risk_free_rate),
            'buy_hold': BuyAndHoldBaseline(),
            'momentum_252': MomentumBaseline(lookback_days=252),
            'momentum_63': MomentumBaseline(lookback_days=63)
        }
        
        # Compute baseline metrics once
        self._baseline_metrics = self._compute_baseline_metrics()
        
        # ZCB hurdle is the MAX of all simple baselines
        self._zcb_sharpe = max(
            m['sharpe_ratio'] for m in self._baseline_metrics.values()
        )
        
        logger.info(
            f"ZCB established: Sharpe hurdle = {self._zcb_sharpe:.3f}"
        )
    
    def _compute_baseline_metrics(self) -> Dict[str, Dict[str, float]]:
        """Compute metrics for all baselines."""
        metrics = {}
        
        for name, baseline in self._baselines.items():
            returns = baseline.generate_returns(self.prices)
            if len(returns) > 0:
                metrics[name] = PerformanceMetrics.compute_all_metrics(
                    returns.values, self.risk_free_rate
                )
            else:
                metrics[name] = {'sharpe_ratio': 0.0}
        
        return metrics
    
    @property
    def zcb_sharpe(self) -> float:
        """Get ZCB Sharpe hurdle."""
        return self._zcb_sharpe
    
    def get_baseline_metrics(self) -> Dict[str, Dict[str, float]]:
        """Get all baseline metrics."""
        return self._baseline_metrics.copy()
    
    def compare_to_zcb(self, strategy_returns: np.ndarray) -> Dict[str, any]:
        """Compare strategy to ZCB.
        
        Args:
            strategy_returns: Strategy return array
            
        Returns:
            Comparison results
        """
        strategy_metrics = PerformanceMetrics.compute_all_metrics(
            strategy_returns, self.risk_free_rate
        )
        
        strategy_sharpe = strategy_metrics['sharpe_ratio']
        beats_zcb = strategy_sharpe > self._zcb_sharpe
        
        return {
            'strategy_sharpe': strategy_sharpe,
            'zcb_sharpe': self._zcb_sharpe,
            'beats_zcb': beats_zcb,
            'sharpe_excess': strategy_sharpe - self._zcb_sharpe,
            'strategy_metrics': strategy_metrics,
            'baseline_metrics': self._baseline_metrics
        }
    
    def freeze(self) -> Dict[str, any]:
        """Freeze ZCB for reproducibility.
        
        Returns a snapshot that can be stored with experiment manifests.
        """
        return {
            'zcb_sharpe': self._zcb_sharpe,
            'baseline_metrics': self._baseline_metrics,
            'risk_free_rate': self.risk_free_rate,
            'price_range': {
                'start': str(self.prices.index.min()),
                'end': str(self.prices.index.max()),
                'num_obs': len(self.prices)
            }
        }
