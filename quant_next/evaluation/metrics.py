"""Performance metric calculations."""

from decimal import Decimal
from typing import List, Optional, Dict, Tuple
import numpy as np
import logging

logger = logging.getLogger(__name__)


class PerformanceMetrics:
    """Calculate performance metrics from return series.
    
    All metrics are computed from daily returns unless specified otherwise.
    Metrics handle edge cases (zero variance, negative returns, etc.) gracefully.
    """
    
    TRADING_DAYS_PER_YEAR = 252
    
    @staticmethod
    def total_return(returns: np.ndarray) -> float:
        """Calculate total cumulative return.
        
        Args:
            returns: Array of period returns (e.g., daily)
            
        Returns:
            Total return as decimal (e.g., 0.50 = 50%)
        """
        if len(returns) == 0:
            return 0.0
        return float(np.prod(1 + returns) - 1)
    
    @staticmethod
    def annualized_return(returns: np.ndarray, 
                         periods_per_year: int = 252) -> float:
        """Calculate annualized return.
        
        Args:
            returns: Array of period returns
            periods_per_year: Number of periods in a year
            
        Returns:
            Annualized return as decimal
        """
        if len(returns) == 0:
            return 0.0
        
        total = PerformanceMetrics.total_return(returns)
        n_periods = len(returns)
        
        if n_periods == 0 or total <= -1:
            return 0.0
        
        years = n_periods / periods_per_year
        if years == 0:
            return 0.0
        
        return float((1 + total) ** (1 / years) - 1)
    
    @staticmethod
    def volatility(returns: np.ndarray, 
                  periods_per_year: int = 252) -> float:
        """Calculate annualized volatility.
        
        Args:
            returns: Array of period returns
            periods_per_year: Number of periods in a year
            
        Returns:
            Annualized volatility as decimal
        """
        if len(returns) < 2:
            return 0.0
        
        std = float(np.std(returns, ddof=1))
        return std * np.sqrt(periods_per_year)
    
    @staticmethod
    def sharpe_ratio(returns: np.ndarray, 
                    risk_free_rate: float = 0.0,
                    periods_per_year: int = 252) -> float:
        """Calculate annualized Sharpe ratio.
        
        Args:
            returns: Array of period returns
            risk_free_rate: Annual risk-free rate
            periods_per_year: Number of periods in a year
            
        Returns:
            Annualized Sharpe ratio
        """
        if len(returns) < 2:
            return 0.0
        
        ann_return = PerformanceMetrics.annualized_return(returns, periods_per_year)
        ann_vol = PerformanceMetrics.volatility(returns, periods_per_year)
        
        if ann_vol == 0:
            return 0.0
        
        return (ann_return - risk_free_rate) / ann_vol
    
    @staticmethod
    def sortino_ratio(returns: np.ndarray,
                     risk_free_rate: float = 0.0,
                     periods_per_year: int = 252) -> float:
        """Calculate Sortino ratio (downside deviation only).
        
        Args:
            returns: Array of period returns
            risk_free_rate: Annual risk-free rate
            periods_per_year: Number of periods in a year
            
        Returns:
            Sortino ratio
        """
        if len(returns) < 2:
            return 0.0
        
        ann_return = PerformanceMetrics.annualized_return(returns, periods_per_year)
        
        # Downside returns only
        downside_returns = returns[returns < 0]
        if len(downside_returns) == 0:
            return float('inf') if ann_return > risk_free_rate else 0.0
        
        downside_std = float(np.std(downside_returns, ddof=1))
        ann_downside = downside_std * np.sqrt(periods_per_year)
        
        if ann_downside == 0:
            return 0.0
        
        return (ann_return - risk_free_rate) / ann_downside
    
    @staticmethod
    def max_drawdown(returns: np.ndarray) -> Tuple[float, int, int]:
        """Calculate maximum drawdown.
        
        Args:
            returns: Array of period returns
            
        Returns:
            Tuple of (max_drawdown, peak_index, trough_index)
            Drawdown is positive (e.g., 0.20 = 20% drawdown)
        """
        if len(returns) == 0:
            return 0.0, 0, 0
        
        # Cumulative wealth
        wealth = np.cumprod(1 + returns)
        
        # Running maximum
        running_max = np.maximum.accumulate(wealth)
        
        # Drawdown series
        drawdowns = (running_max - wealth) / running_max
        
        max_dd = float(np.max(drawdowns))
        trough_idx = int(np.argmax(drawdowns))
        peak_idx = int(np.argmax(wealth[:trough_idx + 1])) if trough_idx > 0 else 0
        
        return max_dd, peak_idx, trough_idx
    
    @staticmethod
    def calmar_ratio(returns: np.ndarray,
                    periods_per_year: int = 252) -> float:
        """Calculate Calmar ratio (return / max drawdown).
        
        Args:
            returns: Array of period returns
            periods_per_year: Number of periods in a year
            
        Returns:
            Calmar ratio
        """
        ann_return = PerformanceMetrics.annualized_return(returns, periods_per_year)
        max_dd, _, _ = PerformanceMetrics.max_drawdown(returns)
        
        if max_dd == 0:
            return float('inf') if ann_return > 0 else 0.0
        
        return ann_return / max_dd
    
    @staticmethod
    def win_rate(returns: np.ndarray) -> float:
        """Calculate win rate (percentage of positive returns).
        
        Args:
            returns: Array of period returns
            
        Returns:
            Win rate as decimal (e.g., 0.55 = 55%)
        """
        if len(returns) == 0:
            return 0.0
        return float(np.sum(returns > 0) / len(returns))
    
    @staticmethod
    def profit_factor(returns: np.ndarray) -> float:
        """Calculate profit factor (gross profits / gross losses).
        
        Args:
            returns: Array of period returns
            
        Returns:
            Profit factor (>1 is profitable)
        """
        gains = np.sum(returns[returns > 0])
        losses = abs(np.sum(returns[returns < 0]))
        
        if losses == 0:
            return float('inf') if gains > 0 else 0.0
        
        return float(gains / losses)
    
    @staticmethod
    def compute_all_metrics(returns: np.ndarray,
                           risk_free_rate: float = 0.0,
                           periods_per_year: int = 252) -> Dict[str, float]:
        """Compute all standard metrics.
        
        Args:
            returns: Array of period returns
            risk_free_rate: Annual risk-free rate
            periods_per_year: Number of periods in a year
            
        Returns:
            Dictionary of metric name -> value
        """
        max_dd, peak_idx, trough_idx = PerformanceMetrics.max_drawdown(returns)
        
        return {
            'total_return': PerformanceMetrics.total_return(returns),
            'annualized_return': PerformanceMetrics.annualized_return(returns, periods_per_year),
            'volatility': PerformanceMetrics.volatility(returns, periods_per_year),
            'sharpe_ratio': PerformanceMetrics.sharpe_ratio(returns, risk_free_rate, periods_per_year),
            'sortino_ratio': PerformanceMetrics.sortino_ratio(returns, risk_free_rate, periods_per_year),
            'max_drawdown': max_dd,
            'calmar_ratio': PerformanceMetrics.calmar_ratio(returns, periods_per_year),
            'win_rate': PerformanceMetrics.win_rate(returns),
            'profit_factor': PerformanceMetrics.profit_factor(returns),
            'num_periods': len(returns),
            'peak_index': peak_idx,
            'trough_index': trough_idx
        }
