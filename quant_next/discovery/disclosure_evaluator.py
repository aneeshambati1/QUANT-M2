"""Evaluation bridge for disclosure flow family.

Connects discovery signals to the walk-forward validation harness
and paper trading engine. Handles:
- Signal-to-trade conversion
- Position management rules
- Performance attribution
- Counterfactual tracking
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import List, Dict, Optional, Tuple, Any
from uuid import UUID
import numpy as np
import pandas as pd
import logging

from quant_next.discovery.disclosure_flow import DisclosureFlowFamily
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.evaluation.walk_forward import WalkForwardValidator
from quant_next.evaluation.metrics import PerformanceMetrics
from quant_next.evaluation.baselines import ZeroComplexityBenchmark

logger = logging.getLogger(__name__)


class DisclosureFlowEvaluator:
    """Evaluate disclosure flow signals through walk-forward validation.
    
    Converts raw signals into a systematic trading rule and evaluates
    against baselines using the standard validation harness.
    """
    
    # Trading rules (pre-registered, not optimized post-hoc)
    ENTRY_DELAY_DAYS = 1          # Enter T+1 after signal (avoid gap risk)
    HOLDING_PERIOD_DAYS = 20      # Fixed holding period for initial validation
    POSITION_WEIGHT = Decimal('0.05')  # 5% per position
    MAX_CONCURRENT_POSITIONS = 10
    
    def __init__(self, family: Optional[DisclosureFlowFamily] = None):
        self.family = family or DisclosureFlowFamily()
    
    def signals_to_return_series(self, signals: List[DiscoverySignal],
                                price_data: Dict[UUID, pd.Series],
                                cost_bps: float = 50.0
                                ) -> pd.Series:
        """Convert discovery signals to a daily portfolio return series.
        
        Simple equal-weight strategy: enter T+1, hold N days, exit.
        Costs deducted at entry and exit.
        
        Args:
            signals: List of discovery signals
            price_data: Security price series (security_id -> Series)
            cost_bps: Round-trip cost in basis points
            
        Returns:
            Daily portfolio return series
        """
        if not signals:
            return pd.Series(dtype=float)
        
        # Collect all dates
        all_dates = set()
        for sec_id, series in price_data.items():
            all_dates.update(series.index)
        
        if not all_dates:
            return pd.Series(dtype=float)
        
        all_dates = sorted(all_dates)
        daily_returns = {d: 0.0 for d in all_dates}
        
        # Track active positions: {date: [(security_id, entry_price, weight)]}
        active_positions: Dict[date, List[Tuple[UUID, float, float]]] = {}
        
        cost_mult = cost_bps / 10000.0
        
        for signal in signals:
            sec_id = signal.security_id
            signal_date = signal.signal_date
            
            if sec_id not in price_data:
                continue
            
            sec_prices = price_data[sec_id]
            
            # Find entry date (T+1 after signal)
            entry_date = self._find_next_trading_date(
                signal_date, all_dates, delay=self.ENTRY_DELAY_DAYS
            )
            if entry_date is None:
                continue
            
            # Find exit date
            exit_date = self._find_future_date(
                entry_date, all_dates, days_ahead=self.HOLDING_PERIOD_DAYS
            )
            if exit_date is None:
                continue
            
            # Get entry and exit prices
            if entry_date not in sec_prices.index or exit_date not in sec_prices.index:
                continue
            
            entry_price = float(sec_prices.loc[entry_date])
            exit_price = float(sec_prices.loc[exit_date])
            
            if entry_price <= 0:
                continue
            
            # Calculate trade return (net of costs)
            gross_return = (exit_price - entry_price) / entry_price
            net_return = gross_return - 2 * cost_mult  # Entry + exit cost
            
            # Weight
            weight = float(self.POSITION_WEIGHT)
            
            # Distribute return across holding period
            # Simplified: attribute entire return to exit date
            # In production, mark-to-market daily
            holding_dates = [
                d for d in all_dates
                if entry_date <= d <= exit_date
            ]
            
            if holding_dates:
                # Equal daily attribution
                daily_contrib = net_return / len(holding_dates) * weight
                for d in holding_dates:
                    daily_returns[d] = daily_returns.get(d, 0.0) + daily_contrib
        
        # Convert to series
        dates_sorted = sorted(daily_returns.keys())
        returns = [daily_returns[d] for d in dates_sorted]
        
        return pd.Series(returns, index=pd.DatetimeIndex(dates_sorted))
    
    def evaluate(self, signals: List[DiscoverySignal],
                price_data: Dict[UUID, pd.Series],
                benchmark_prices: pd.Series,
                train_days: int = 252,
                test_days: int = 63,
                step_days: int = 21,
                cost_bps: float = 50.0
                ) -> Dict[str, Any]:
        """Run complete walk-forward evaluation.
        
        Args:
            signals: All discovery signals
            price_data: Security price data
            benchmark_prices: Benchmark price series (e.g., Nifty Midcap 150)
            train_days: Training window
            test_days: Test window
            step_days: Step size
            cost_bps: Round-trip cost in bps
            
        Returns:
            Complete evaluation results
        """
        # Generate strategy returns
        strategy_returns = self.signals_to_return_series(
            signals, price_data, cost_bps
        )
        
        if len(strategy_returns) < train_days + test_days:
            return {
                'error': 'Insufficient data for walk-forward',
                'available_days': len(strategy_returns),
                'required_days': train_days + test_days
            }
        
        # Run walk-forward
        validator = WalkForwardValidator(
            train_days=train_days,
            test_days=test_days,
            step_days=step_days,
            embargo_days=5,
            purge_label_days=self.HOLDING_PERIOD_DAYS + 5
        )
        
        wf_results = validator.run_validation(strategy_returns)
        wf_summary = validator.summarize_results(wf_results)
        
        # Compute benchmark metrics for comparison
        benchmark_returns = benchmark_prices.pct_change().dropna()
        benchmark_metrics = PerformanceMetrics.compute_all_metrics(
            benchmark_returns.values
        )
        
        # Strategy aggregate metrics
        strategy_metrics = PerformanceMetrics.compute_all_metrics(
            strategy_returns.values
        )
        
        # Comparison
        comparison = {
            'strategy_oos_sharpe_mean': wf_summary['oos_sharpe']['mean'],
            'benchmark_sharpe': benchmark_metrics['sharpe_ratio'],
            'sharpe_excess': (
                wf_summary['oos_sharpe']['mean'] - benchmark_metrics['sharpe_ratio']
            ),
            'strategy_oos_return_mean': wf_summary['oos_return']['mean'],
            'benchmark_return': benchmark_metrics['annualized_return'],
            'return_excess': (
                wf_summary['oos_return']['mean'] - benchmark_metrics['annualized_return']
            ),
            'consistency_positive_sharpe': wf_summary['consistency']['positive_sharpe_pct'],
            'num_splits': wf_summary['num_splits']
        }
        
        result = {
            'family': self.family.family_name,
            'total_signals': len(signals),
            'strategy_metrics': strategy_metrics,
            'benchmark_metrics': benchmark_metrics,
            'walk_forward_summary': wf_summary,
            'comparison': comparison,
            'parameters': {
                'entry_delay_days': self.ENTRY_DELAY_DAYS,
                'holding_period_days': self.HOLDING_PERIOD_DAYS,
                'position_weight': str(self.POSITION_WEIGHT),
                'cost_bps': cost_bps,
                'train_days': train_days,
                'test_days': test_days,
                'step_days': step_days
            }
        }
        
        logger.info(
            f"Disclosure flow evaluation: OOS Sharpe={comparison['strategy_oos_sharpe_mean']:.3f} "
            f"vs benchmark={comparison['benchmark_sharpe']:.3f} "
            f"(excess={comparison['sharpe_excess']:+.3f})"
        )
        
        return result
    
    def _find_next_trading_date(self, after_date: date,
                               all_dates: List[date],
                               delay: int = 1) -> Optional[date]:
        """Find the Nth trading date after a given date."""
        after_cmp = after_date if isinstance(after_date, date) else after_date.date() if hasattr(after_date, 'date') else after_date
        count = 0
        for d in all_dates:
            d_cmp = d.date() if hasattr(d, 'date') and callable(d.date) else d
            if d_cmp > after_cmp:
                count += 1
                if count >= delay:
                    return d.date() if hasattr(d, 'date') and callable(d.date) else d
        return None
    
    def _find_future_date(self, from_date: date,
                         all_dates: List[date],
                         days_ahead: int) -> Optional[date]:
        """Find a date approximately N trading days ahead."""
        from_cmp = from_date if isinstance(from_date, date) else from_date.date() if hasattr(from_date, 'date') else from_date
        count = 0
        for d in all_dates:
            d_cmp = d.date() if hasattr(d, 'date') and callable(d.date) else d
            if d_cmp >= from_cmp:
                count += 1
                if count >= days_ahead:
                    return d.date() if hasattr(d, 'date') and callable(d.date) else d
        return None
