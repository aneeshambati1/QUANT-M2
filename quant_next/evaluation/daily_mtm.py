"""Daily portfolio mark-to-market calculation."""

from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass, field
import numpy as np
import pandas as pd
import logging

from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator, NAVSnapshot

logger = logging.getLogger(__name__)


@dataclass
class DailyMTMRecord:
    """Daily mark-to-market record.
    
    Captures complete portfolio state at end of each trading day.
    """
    trade_date: date
    nav: Decimal
    cash: Decimal
    securities_value: Decimal
    positions: Dict[str, Dict[str, any]]  # security_id -> position info
    daily_return: Optional[float] = None
    cumulative_return: float = 0.0
    drawdown: float = 0.0
    peak_nav: Decimal = Decimal('0')
    
    def to_dict(self) -> Dict:
        """Serialize to dictionary."""
        return {
            'trade_date': self.trade_date.isoformat(),
            'nav': str(self.nav),
            'cash': str(self.cash),
            'securities_value': str(self.securities_value),
            'daily_return': self.daily_return,
            'cumulative_return': self.cumulative_return,
            'drawdown': self.drawdown,
            'peak_nav': str(self.peak_nav),
            'num_positions': len(self.positions)
        }


class DailyMTMCalculator:
    """Calculate daily portfolio mark-to-market.
    
    Produces a complete daily return series suitable for
    performance analysis and walk-forward validation.
    
    Key features:
    - Includes all simultaneous holdings (covariance captured)
    - Accounts for cash, fees, partial fills
    - Tracks drawdown from peak
    - Supports counterfactual analysis
    """
    
    def __init__(self, tax_lots: TaxLotLedger, cash_ledger: CashLedger,
                nav_calculator: NAVCalculator):
        self.tax_lots = tax_lots
        self.cash = cash_ledger
        self.nav_calc = nav_calculator
        self._mtm_history: List[DailyMTMRecord] = []
        self._peak_nav: Decimal = Decimal('0')
    
    def calculate_daily_mtm(self, trade_date: date,
                           security_prices: Dict[UUID, Decimal]) -> DailyMTMRecord:
        """Calculate MTM for a specific date.
        
        Args:
            trade_date: Valuation date
            security_prices: Current prices by security ID
            
        Returns:
            DailyMTMRecord
        """
        if type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if self._mtm_history and trade_date <= self._mtm_history[-1].trade_date:
            raise ValueError("daily MTM dates must be strictly increasing and unique")

        # This calculator advances the simulated book sequentially. Capture
        # the current session's lot quantities explicitly so NAV does not infer
        # historical positions from a mutable ledger with no valuation clock.
        position_quantities: Dict[UUID, Decimal] = {}
        for lot in self.tax_lots._lots.values():
            if lot.remaining_quantity > 0:
                position_quantities[lot.security_id] = (
                    position_quantities.get(lot.security_id, Decimal("0"))
                    + lot.remaining_quantity
                )
        nav_snapshot = self.nav_calc.calculate_nav(
            trade_date,
            security_prices,
            position_quantities=position_quantities,
        )
        
        # Update peak NAV
        if nav_snapshot.nav > self._peak_nav:
            self._peak_nav = nav_snapshot.nav
        
        # Calculate drawdown
        drawdown = 0.0
        if self._peak_nav > 0:
            drawdown = float((self._peak_nav - nav_snapshot.nav) / self._peak_nav)
        
        # Calculate daily return
        daily_return = None
        if self._mtm_history:
            prev_nav = self._mtm_history[-1].nav
            if prev_nav > 0:
                daily_return = float((nav_snapshot.nav - prev_nav) / prev_nav)
        
        # Calculate cumulative return
        if self._mtm_history:
            initial_nav = self._mtm_history[0].nav
            if initial_nav > 0:
                cumulative = float((nav_snapshot.nav - initial_nav) / initial_nav)
            else:
                cumulative = 0.0
        else:
            cumulative = 0.0
        
        # Build position details
        positions = {}
        for lot in self.tax_lots._lots.values():
            if lot.remaining_quantity > 0:
                sec_id = str(lot.security_id)
                if sec_id not in positions:
                    positions[sec_id] = {
                        'quantity': Decimal('0'),
                        'cost_basis': Decimal('0'),
                        'market_value': Decimal('0')
                    }
                
                positions[sec_id]['quantity'] += lot.remaining_quantity
                positions[sec_id]['cost_basis'] += lot.total_cost_basis
                
                price = security_prices.get(lot.security_id, Decimal('0'))
                positions[sec_id]['market_value'] += lot.remaining_quantity * price
        
        record = DailyMTMRecord(
            trade_date=trade_date,
            nav=nav_snapshot.nav,
            cash=nav_snapshot.settled_cash,
            securities_value=nav_snapshot.securities_value,
            positions=positions,
            daily_return=daily_return,
            cumulative_return=cumulative,
            drawdown=drawdown,
            peak_nav=self._peak_nav
        )
        
        self._mtm_history.append(record)
        
        return_str = f"{daily_return:.4%}" if daily_return is not None else "N/A"
        logger.debug(
            f"MTM {trade_date}: NAV={nav_snapshot.nav:.2f}, "
            f"return={return_str}"
        )
        
        return record
    
    def get_return_series(self) -> pd.Series:
        """Get daily return series.
        
        Returns:
            Pandas Series of daily returns indexed by date
        """
        if not self._mtm_history:
            return pd.Series(dtype=float)
        
        dates = [r.trade_date for r in self._mtm_history if r.daily_return is not None]
        returns = [r.daily_return for r in self._mtm_history if r.daily_return is not None]
        
        return pd.Series(returns, index=pd.DatetimeIndex(dates))
    
    def get_nav_series(self) -> pd.Series:
        """Get NAV series."""
        if not self._mtm_history:
            return pd.Series(dtype=float)
        
        dates = [r.trade_date for r in self._mtm_history]
        navs = [float(r.nav) for r in self._mtm_history]
        
        return pd.Series(navs, index=pd.DatetimeIndex(dates))
    
    def get_drawdown_series(self) -> pd.Series:
        """Get drawdown series."""
        if not self._mtm_history:
            return pd.Series(dtype=float)
        
        dates = [r.trade_date for r in self._mtm_history]
        drawdowns = [r.drawdown for r in self._mtm_history]
        
        return pd.Series(drawdowns, index=pd.DatetimeIndex(dates))
    
    def reset(self) -> None:
        """Reset MTM history."""
        self._mtm_history = []
        self._peak_nav = Decimal('0')
    
    def get_summary(self) -> Dict:
        """Get MTM summary statistics."""
        if not self._mtm_history:
            return {'error': 'No MTM history'}
        
        returns = self.get_return_series()
        
        if len(returns) == 0:
            return {'error': 'No returns calculated'}
        
        from quant_next.evaluation.metrics import PerformanceMetrics
        
        metrics = PerformanceMetrics.compute_all_metrics(returns.values)
        
        return {
            'start_date': self._mtm_history[0].trade_date.isoformat(),
            'end_date': self._mtm_history[-1].trade_date.isoformat(),
            'num_days': len(self._mtm_history),
            'final_nav': str(self._mtm_history[-1].nav),
            'peak_nav': str(self._peak_nav),
            **metrics
        }
