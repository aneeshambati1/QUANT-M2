"""Label-aware purging and embargo utilities."""

from datetime import date, timedelta
from typing import List, Set, Tuple, Optional
import pandas as pd
import numpy as np
import logging

logger = logging.getLogger(__name__)


class PurgingEngine:
    """Handle label-aware purging for walk-forward validation.
    
    Purging removes training samples whose label windows overlap
    with the test period. This prevents look-ahead bias when labels
    span multiple periods (e.g., forward returns).
    
    Key insight: A blanket embargo equal to max holding period is
    wasteful. Proper purging uses per-observation label intervals.
    """
    
    @staticmethod
    def compute_purge_set(train_dates: List[date],
                         test_start: date,
                         label_horizon_days: int) -> Set[date]:
        """Compute dates to purge from training set.
        
        Args:
            train_dates: All training dates
            test_start: Start of test period
            label_horizon_days: Number of days labels look forward
            
        Returns:
            Set of dates to remove from training
        """
        # Any training date whose label window extends into test period
        # must be purged
        cutoff = test_start - timedelta(days=label_horizon_days)
        
        purge_set = {d for d in train_dates if d > cutoff and d < test_start}
        
        logger.debug(
            f"Purge set: {len(purge_set)} dates removed "
            f"(cutoff={cutoff}, test_start={test_start})"
        )
        
        return purge_set
    
    @staticmethod
    def compute_purge_set_variable_horizon(
        train_dates: List[date],
        test_start: date,
        label_horizons: dict
    ) -> Set[date]:
        """Compute purge set with variable label horizons per observation.
        
        Args:
            train_dates: All training dates
            test_start: Start of test period
            label_horizons: Dict mapping date -> label horizon in days
            
        Returns:
            Set of dates to remove from training
        """
        purge_set = set()
        
        for d in train_dates:
            if d >= test_start:
                continue
            
            horizon = label_horizons.get(d, 0)
            label_end = d + timedelta(days=horizon)
            
            if label_end >= test_start:
                purge_set.add(d)
        
        return purge_set
    
    @staticmethod
    def apply_embargo(train_end: date,
                     embargo_days: int,
                     available_dates: List[date]) -> date:
        """Apply embargo gap after training period.
        
        Args:
            train_end: Last training date
            embargo_days: Number of embargo days
            available_dates: Sorted list of available trading dates
            
        Returns:
            First valid test date (after embargo)
        """
        # Find train_end index
        try:
            train_end_idx = available_dates.index(train_end)
        except ValueError:
            raise ValueError(f"train_end {train_end} not in available_dates")
        
        # Add embargo
        embargo_end_idx = min(train_end_idx + embargo_days, len(available_dates) - 1)
        
        # Test starts after embargo
        test_start_idx = embargo_end_idx + 1
        
        if test_start_idx >= len(available_dates):
            raise ValueError("Insufficient dates after embargo")
        
        return available_dates[test_start_idx]
    
    @staticmethod
    def validate_no_overlap(train_dates: Set[date],
                           test_dates: Set[date],
                           purge_dates: Set[date]) -> bool:
        """Validate that train, test, and purge sets don't overlap improperly.
        
        Args:
            train_dates: Training dates (before purging)
            test_dates: Test dates
            purge_dates: Purged dates
            
        Returns:
            True if validation passes
        """
        # Train and test should never overlap
        train_test_overlap = train_dates & test_dates
        if train_test_overlap:
            logger.error(f"Train/test overlap: {train_test_overlap}")
            return False
        
        # Purge should be subset of train
        if not purge_dates.issubset(train_dates):
            logger.error("Purge dates not subset of train dates")
            return False
        
        # After purging, effective train should not overlap test
        effective_train = train_dates - purge_dates
        if effective_train & test_dates:
            logger.error("Effective train overlaps test after purging")
            return False
        
        return True


class DependenceEstimator:
    """Estimate dependence structure for embargo calibration.
    
    Rather than using arbitrary embargo lengths, estimate the
    actual serial dependence in returns to calibrate embargo.
    """
    
    @staticmethod
    def estimate_autocorrelation(returns: np.ndarray,
                                max_lag: int = 20) -> List[float]:
        """Estimate autocorrelation at various lags.
        
        Args:
            returns: Return series
            max_lag: Maximum lag to compute
            
        Returns:
            List of autocorrelations at lags 0, 1, ..., max_lag
        """
        if len(returns) < max_lag + 1:
            return [1.0]
        
        acf = [1.0]  # Lag 0 is always 1
        
        mean_r = np.mean(returns)
        var_r = np.var(returns)
        
        if var_r == 0:
            return acf + [0.0] * max_lag
        
        for lag in range(1, max_lag + 1):
            if lag >= len(returns):
                break
            
            cov = np.mean((returns[:-lag] - mean_r) * (returns[lag:] - mean_r))
            acf.append(cov / var_r)
        
        return acf
    
    @staticmethod
    def suggest_embargo_days(returns: np.ndarray,
                            significance_threshold: float = 0.05) -> int:
        """Suggest embargo days based on autocorrelation decay.
        
        Args:
            returns: Return series
            significance_threshold: Autocorrelation threshold
            
        Returns:
            Suggested embargo days
        """
        acf = DependenceEstimator.estimate_autocorrelation(returns, max_lag=30)
        
        # Find first lag where |ACF| drops below threshold
        for lag, corr in enumerate(acf[1:], start=1):
            if abs(corr) < significance_threshold:
                return lag
        
        # If never drops below, use max lag
        return len(acf) - 1
    
    @staticmethod
    def estimate_effective_sample_size(returns: np.ndarray) -> float:
        """Estimate effective sample size accounting for autocorrelation.
        
        Uses the formula: N_eff = N * (1 - rho) / (1 + rho)
        where rho is lag-1 autocorrelation.
        
        Args:
            returns: Return series
            
        Returns:
            Effective sample size
        """
        if len(returns) < 2:
            return float(len(returns))
        
        acf = DependenceEstimator.estimate_autocorrelation(returns, max_lag=1)
        rho = acf[1] if len(acf) > 1 else 0.0
        
        # Clamp rho to avoid division issues
        rho = max(-0.99, min(0.99, rho))
        
        n = len(returns)
        n_eff = n * (1 - rho) / (1 + rho)
        
        return max(1.0, n_eff)
