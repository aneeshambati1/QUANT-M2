"""Portfolio NAV calculation."""

from datetime import date, datetime
from decimal import Decimal
from typing import Dict, Optional, List
from uuid import UUID
from dataclasses import dataclass
import logging

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.tax_lots import TaxLotLedger

logger = logging.getLogger(__name__)


@dataclass
class NAVSnapshot:
    """Portfolio NAV snapshot at a point in time.
    
    Attributes:
        timestamp: Snapshot timestamp
        settled_cash: Settled cash balance
        unsettled_receivables: Pending cash inflows
        unsettled_payables: Pending cash outflows
        restricted_cash: Restricted/margin cash
        securities_value: Market value of securities
        gross_assets: Total assets before liabilities
        accrued_fees: Accrued but unpaid fees
        tax_accruals: Accrued tax liabilities
        nav: Net asset value
        position_count: Number of open positions
    """
    timestamp: datetime
    settled_cash: Decimal
    unsettled_receivables: Decimal
    unsettled_payables: Decimal
    restricted_cash: Decimal
    securities_value: Decimal
    gross_assets: Decimal
    accrued_fees: Decimal
    tax_accruals: Decimal
    nav: Decimal
    position_count: int
    
    @property
    def total_cash(self) -> Decimal:
        """Total cash including unsettled."""
        return self.settled_cash + self.unsettled_receivables
    
    @property
    def available_cash(self) -> Decimal:
        """Cash available for new investments."""
        return self.settled_cash - self.restricted_cash
    
    @property
    def liabilities(self) -> Decimal:
        """Total liabilities."""
        return self.unsettled_payables + self.accrued_fees + self.tax_accruals


class NAVCalculator:
    """Calculate portfolio NAV with proper accounting.
    
    Ensures:
    - No double-counting of collateral
    - Proper treatment of unsettled items
    - Accurate securities valuation
    - Complete liability recognition
    """
    
    def __init__(self, cash_ledger: CashLedger, tax_lot_ledger: TaxLotLedger):
        self.cash_ledger = cash_ledger
        self.tax_lot_ledger = tax_lot_ledger
        self._accrued_fees: Decimal = Decimal('0')
        self._tax_accruals: Decimal = Decimal('0')
    
    def calculate_nav(self, as_of: date,
                     security_prices: Dict[UUID, Decimal]) -> NAVSnapshot:
        """Calculate NAV at a specific date.
        
        Args:
            as_of: Valuation date
            security_prices: Current prices by security ID
            
        Returns:
            NAV snapshot
        """
        # Get cash position
        cash_position = self.cash_ledger.get_position()
        
        # Calculate securities value
        securities_value = Decimal('0')
        position_count = 0
        
        # Get all securities with positions
        all_lots = self.tax_lot_ledger._lots.values()
        securities_with_positions = set(
            lot.security_id for lot in all_lots 
            if lot.remaining_quantity > 0
        )
        
        for security_id in securities_with_positions:
            quantity = self.tax_lot_ledger.get_total_position(security_id)
            if quantity > 0:
                price = security_prices.get(security_id)
                if price is None:
                    logger.warning(f"No price available for security {security_id}")
                    continue
                
                market_value = quantity * price
                securities_value += market_value
                position_count += 1
        
        # Calculate gross assets
        gross_assets = (
            cash_position.settled_cash +
            cash_position.unsettled_receivables +
            securities_value
        )
        
        # Calculate NAV
        nav = (
            gross_assets -
            cash_position.unsettled_payables -
            cash_position.restricted_cash -
            self._accrued_fees -
            self._tax_accruals
        )
        
        snapshot = NAVSnapshot(
            timestamp=datetime.combine(as_of, datetime.min.time()),
            settled_cash=cash_position.settled_cash,
            unsettled_receivables=cash_position.unsettled_receivables,
            unsettled_payables=cash_position.unsettled_payables,
            restricted_cash=cash_position.restricted_cash,
            securities_value=securities_value,
            gross_assets=gross_assets,
            accrued_fees=self._accrued_fees,
            tax_accruals=self._tax_accruals,
            nav=nav,
            position_count=position_count
        )
        
        logger.debug(f"NAV calculated: {nav} ({position_count} positions)")
        return snapshot
    
    def update_accruals(self, accrued_fees: Decimal, tax_accruals: Decimal) -> None:
        """Update accrued fees and tax accruals.
        
        Args:
            accrued_fees: Total accrued fees
            tax_accruals: Total accrued taxes
        """
        self._accrued_fees = accrued_fees
        self._tax_accruals = tax_accruals
    
    def validate_nav_components(self, nav_snapshot: NAVSnapshot) -> List[str]:
        """Validate NAV calculation components.
        
        Returns:
            List of validation errors (empty if valid)
        """
        errors = []
        
        # Verify NAV equation
        expected_nav = (
            nav_snapshot.gross_assets -
            nav_snapshot.unsettled_payables -
            nav_snapshot.restricted_cash -
            nav_snapshot.accrued_fees -
            nav_snapshot.tax_accruals
        )
        
        if abs(nav_snapshot.nav - expected_nav) > Decimal('0.01'):
            errors.append(
                f"NAV mismatch: calculated {nav_snapshot.nav}, "
                f"expected {expected_nav}"
            )
        
        # Verify gross assets
        expected_gross = (
            nav_snapshot.settled_cash +
            nav_snapshot.unsettled_receivables +
            nav_snapshot.securities_value
        )
        
        if abs(nav_snapshot.gross_assets - expected_gross) > Decimal('0.01'):
            errors.append(
                f"Gross assets mismatch: {nav_snapshot.gross_assets} vs {expected_gross}"
            )
        
        # Check for negative NAV (warning, not error)
        if nav_snapshot.nav < 0:
            logger.warning(f"Negative NAV: {nav_snapshot.nav}")
        
        return errors
    
    def get_allocation_summary(self, nav_snapshot: NAVSnapshot) -> Dict[str, Decimal]:
        """Get portfolio allocation summary.
        
        Returns:
            Dictionary with allocation percentages
        """
        if nav_snapshot.nav <= 0:
            return {}
        
        return {
            'cash_pct': nav_snapshot.settled_cash / nav_snapshot.nav,
            'securities_pct': nav_snapshot.securities_value / nav_snapshot.nav,
            'unsettled_pct': nav_snapshot.unsettled_receivables / nav_snapshot.nav,
            'restricted_pct': nav_snapshot.restricted_cash / nav_snapshot.nav
        }
