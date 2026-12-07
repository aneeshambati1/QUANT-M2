"""Walk-forward validation with purging and embargo."""

from datetime import date, timedelta
from typing import List, Tuple, Optional, Dict, Any, Callable
from dataclasses import dataclass, field
import numpy as np
import pandas as pd
import logging

from quant_next.evaluation.metrics import PerformanceMetrics

logger = logging.getLogger(__name__)


@dataclass
class WalkForwardSplit:
    """Single train/test split in walk-forward validation.
    
    Attributes:
        split_id: Unique identifier
        train_start: Training period start date
        train_end: Training period end date
        test_start: Test period start date (after purge gap)
        test_end: Test period end date
        embargo_end: End of embargo period (between train and test)
        purge_dates: Dates purged from training set
    """
    split_id: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    embargo_end: date
    purge_dates: List[date] = field(default_factory=list)
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'split_id': self.split_id,
            'train_start': self.train_start.isoformat(),
            'train_end': self.train_end.isoformat(),
            'test_start': self.test_start.isoformat(),
            'test_end': self.test_end.isoformat(),
            'embargo_end': self.embargo_end.isoformat(),
            'num_purge_dates': len(self.purge_dates)
        }


@dataclass
class WalkForwardResult:
    """Results from a single walk-forward split.
    
    Attributes:
        split: The split configuration
        train_metrics: Metrics on training period
        test_metrics: Metrics on test period
        train_returns: Raw training returns
        test_returns: Raw test returns
        metadata: Additional metadata
    """
    split: WalkForwardSplit
    train_metrics: Dict[str, float]
    test_metrics: Dict[str, float]
    train_returns: np.ndarray
    test_returns: np.ndarray
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    @property
    def oos_sharpe(self) -> float:
        """Out-of-sample Sharpe ratio."""
        return self.test_metrics.get('sharpe_ratio', 0.0)
    
    @property
    def oos_return(self) -> float:
        """Out-of-sample annualized return."""
        return self.test_metrics.get('annualized_return', 0.0)


class WalkForwardValidator:
    """Walk-forward validation with proper purging and embargo.
    
    Implements López de Prado's purged K-fold cross-validation adapted
    for time series. Key features:
    
    - Purging: Removes training samples whose labels overlap with test period
    - Embargo: Adds gap between train and test to prevent leakage
    - Expanding or rolling window support
    - Date-aware splitting (respects trading calendar)
    
    Critical: Random train/test splits are INVALID for time series.
    """
    
    def __init__(self, 
                 train_days: int = 252,
                 test_days: int = 63,
                 step_days: int = 21,
                 embargo_days: int = 5,
                 purge_label_days: int = 20,
                 expanding_window: bool = True):
        """Initialize walk-forward validator.
        
        Args:
            train_days: Training window size in trading days
            test_days: Test window size in trading days
            step_days: Step size between consecutive splits
            embargo_days: Gap between train end and test start
            purge_label_days: Days to purge from training (label horizon)
            expanding_window: If True, training window expands; if False, rolls
        """
        self.train_days = train_days
        self.test_days = test_days
        self.step_days = step_days
        self.embargo_days = embargo_days
        self.purge_label_days = purge_label_days
        self.expanding_window = expanding_window
        
        logger.info(
            f"WalkForwardValidator initialized: "
            f"train={train_days}d, test={test_days}d, step={step_days}d, "
            f"embargo={embargo_days}d, purge={purge_label_days}d, "
            f"expanding={expanding_window}"
        )
    
    def generate_splits(self, available_dates: List[date]) -> List[WalkForwardSplit]:
        """Generate walk-forward splits from available dates.
        
        Args:
            available_dates: Sorted list of trading dates
            
        Returns:
            List of WalkForwardSplit objects
        """
        if len(available_dates) < self.train_days + self.embargo_days + self.test_days:
            raise ValueError(
                f"Insufficient dates: need at least "
                f"{self.train_days + self.embargo_days + self.test_days}, "
                f"got {len(available_dates)}"
            )
        
        splits = []
        split_id = 0
        
        # Calculate starting index based on window type
        if self.expanding_window:
            # First split starts at minimum training size
            current_train_start_idx = 0
        else:
            # Rolling window: fixed training size
            current_train_start_idx = 0
        
        while True:
            # Determine training window
            if self.expanding_window:
                train_start_idx = 0
            else:
                train_start_idx = current_train_start_idx
            
            train_end_idx = train_start_idx + self.train_days - 1
            
            # Check if we have enough data
            if train_end_idx >= len(available_dates):
                break
            
            # Embargo period
            embargo_end_idx = train_end_idx + self.embargo_days
            
            # Test window
            test_start_idx = embargo_end_idx + 1
            test_end_idx = test_start_idx + self.test_days - 1
            
            # Check if test window fits
            if test_end_idx >= len(available_dates):
                break
            
            # Calculate purge dates (training dates whose labels overlap test)
            purge_start_idx = max(0, train_end_idx - self.purge_label_days + 1)
            purge_end_idx = train_end_idx
            purge_dates = available_dates[purge_start_idx:purge_end_idx + 1]
            
            split = WalkForwardSplit(
                split_id=split_id,
                train_start=available_dates[train_start_idx],
                train_end=available_dates[train_end_idx],
                test_start=available_dates[test_start_idx],
                test_end=available_dates[test_end_idx],
                embargo_end=available_dates[min(embargo_end_idx, len(available_dates) - 1)],
                purge_dates=purge_dates
            )
            
            splits.append(split)
            split_id += 1
            
            # Move to next split
            current_train_start_idx += self.step_days
            
            # Safety check
            if current_train_start_idx + self.train_days > len(available_dates):
                break
        
        logger.info(f"Generated {len(splits)} walk-forward splits")
        return splits
    
    def run_validation(self, 
                      returns_series: pd.Series,
                      strategy_func: Optional[Callable] = None,
                      risk_free_rate: float = 0.0) -> List[WalkForwardResult]:
        """Run walk-forward validation on a returns series.
        
        Args:
            returns_series: Daily returns indexed by date
            strategy_func: Optional function to retrain strategy on each train set
            risk_free_rate: Annual risk-free rate for Sharpe calculation
            
        Returns:
            List of WalkForwardResult objects
        """
        available_dates = sorted(returns_series.index.tolist())
        splits = self.generate_splits(available_dates)
        
        results = []
        
        for split in splits:
            logger.debug(f"Processing split {split.split_id}")
            
            # Get training and test returns
            train_mask = (returns_series.index >= split.train_start) & \
                        (returns_series.index <= split.train_end)
            test_mask = (returns_series.index >= split.test_start) & \
                       (returns_series.index <= split.test_end)
            
            # Apply purging to training set
            purge_mask = ~returns_series.index.isin(split.purge_dates)
            train_returns = returns_series[train_mask & purge_mask].values
            test_returns = returns_series[test_mask].values
            
            if len(train_returns) == 0 or len(test_returns) == 0:
                logger.warning(f"Split {split.split_id}: empty train or test set")
                continue
            
            # Compute metrics
            train_metrics = PerformanceMetrics.compute_all_metrics(
                train_returns, risk_free_rate
            )
            test_metrics = PerformanceMetrics.compute_all_metrics(
                test_returns, risk_free_rate
            )
            
            result = WalkForwardResult(
                split=split,
                train_metrics=train_metrics,
                test_metrics=test_metrics,
                train_returns=train_returns,
                test_returns=test_returns,
                metadata={
                    'train_size': len(train_returns),
                    'test_size': len(test_returns),
                    'purged_count': len(split.purge_dates)
                }
            )
            
            results.append(result)
        
        logger.info(f"Completed validation: {len(results)} splits processed")
        return results
    
    def summarize_results(self, results: List[WalkForwardResult]) -> Dict[str, Any]:
        """Summarize walk-forward validation results.
        
        Args:
            results: List of WalkForwardResult objects
            
        Returns:
            Summary statistics dictionary
        """
        if not results:
            return {'error': 'No results to summarize'}
        
        oos_sharpes = [r.oos_sharpe for r in results]
        oos_returns = [r.oos_return for r in results]
        oos_drawdowns = [r.test_metrics['max_drawdown'] for r in results]
        
        summary = {
            'num_splits': len(results),
            'oos_sharpe': {
                'mean': float(np.mean(oos_sharpes)),
                'std': float(np.std(oos_sharpes)),
                'median': float(np.median(oos_sharpes)),
                'min': float(np.min(oos_sharpes)),
                'max': float(np.max(oos_sharpes))
            },
            'oos_return': {
                'mean': float(np.mean(oos_returns)),
                'std': float(np.std(oos_returns)),
                'median': float(np.median(oos_returns)),
                'min': float(np.min(oos_returns)),
                'max': float(np.max(oos_returns))
            },
            'oos_max_drawdown': {
                'mean': float(np.mean(oos_drawdowns)),
                'max': float(np.max(oos_drawdowns))
            },
            'consistency': {
                'positive_sharpe_pct': float(np.mean([s > 0 for s in oos_sharpes])),
                'positive_return_pct': float(np.mean([r > 0 for r in oos_returns]))
            }
        }
        
        return summary
