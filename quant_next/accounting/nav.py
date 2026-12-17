"""Portfolio NAV calculation."""

from datetime import date, datetime
from decimal import Decimal
from typing import Dict, Optional, List, Mapping, Tuple
from uuid import UUID
from dataclasses import dataclass
import logging

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.position_history import PositionHistory

logger = logging.getLogger(__name__)


class IncompleteValuationError(Exception):
    """Raised when a required security price is missing for NAV valuation.

    A missing price must never silently omit a position and return an
    apparently valid NAV (Batch 2A / D2).
    """

    def __init__(self, missing_securities: List[UUID]):
        self.missing_securities = list(missing_securities)
        super().__init__(
            f"Missing prices for {len(self.missing_securities)} securities: "
            + ", ".join(str(s) for s in self.missing_securities)
        )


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
    valuation_complete: bool = True
    missing_price_securities: Optional[List[UUID]] = None
    
    def __post_init__(self):
        if self.missing_price_securities is None:
            self.missing_price_securities = []
    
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
        self._accrual_history: List[Tuple[date, Decimal, Decimal]] = []
    
    @staticmethod
    def _cash_components_as_of(cash_ledger, as_of: date):
        """True point-in-time cash components from the audit trail.
        
        D1: only transactions with transaction_date <= as_of are visible
        at all (a future sale must not appear even as a receivable);
        among visible transactions, settlement_date <= as_of determines
        settled vs unsettled. Read-only: never mutates the ledger clock.
        
        Returns (settled, receivables, payables, restricted).
        """
        settled = Decimal('0')
        receivables = Decimal('0')
        payables = Decimal('0')
        for txn in cash_ledger.get_transactions():
            if txn.transaction_date > as_of:
                continue  # future transaction: invisible at this date
            if txn.settlement_date <= as_of:
                settled += txn.amount
            elif txn.amount > 0:
                receivables += txn.amount
            else:
                payables += abs(txn.amount)
        restricted = cash_ledger.get_position(as_of=as_of).restricted_cash
        return settled, receivables, payables, restricted
    
    def calculate_nav(self, as_of: date,
                     security_prices: Dict[UUID, Decimal],
                     allow_incomplete: bool = False,
                     position_quantities: Optional[Mapping[UUID, Decimal]] = None) -> NAVSnapshot:
        """Calculate NAV at a specific date.
        
        Args:
            as_of: Valuation date. Cash components are reconstructed
                point-in-time from the transaction audit trail: future
                transactions are entirely invisible; settlement splits
                use this date. Never mutates the ledger clock.
            security_prices: Prices by security ID
            allow_incomplete: If True, missing prices produce a snapshot
                explicitly flagged ``valuation_complete=False`` with the
                missing securities listed. Default False raises
                IncompleteValuationError.
            position_quantities: Point-in-time economic position quantities
                keyed by canonical instrument ID. Required whenever as_of
                differs from the cash ledger's valuation clock; for historical
                NAV supply verified PositionHistory.positions_as_of() output.
            
        Returns:
            NAV snapshot
            
        Raises:
            IncompleteValuationError: If a price is missing and
                allow_incomplete is False.
        
        NAV fails closed whenever the requested date differs from the ledger
        valuation clock and no explicit point-in-time quantity map is supplied.
        """
        if type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date")
        if not isinstance(security_prices, Mapping):
            raise TypeError("security_prices must be a mapping")
        for security_id, price in security_prices.items():
            if not isinstance(security_id, UUID):
                raise TypeError("security price keys must be canonical UUIDs")
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError("security prices must be positive finite Decimals")

        # D1: true point-in-time cash reconstruction (no future leakage).
        settled, receivables, payables, restricted = (
            self._cash_components_as_of(self.cash_ledger, as_of)
        )
        from quant_next.accounting.cash_ledger import CashPosition
        cash_position = CashPosition(
            settled_cash=settled,
            unsettled_receivables=receivables,
            unsettled_payables=payables,
            restricted_cash=restricted
        )
        
        accrued_fees, tax_accruals = self._accruals_as_of(as_of)

        # Calculate securities value
        securities_value = Decimal('0')
        position_count = 0
        
        # A supplied point-in-time position map takes precedence over the
        # mutable current tax-lot view. Without an explicit cash-ledger clock,
        # the current book is treated as today's state; it cannot be projected
        # backward or forward as if it were a historical position snapshot.
        valuation_clock = self.cash_ledger.as_of or date.today()
        has_lot_history = bool(self.tax_lot_ledger._lots)
        if (
            position_quantities is None
            and as_of != valuation_clock
            and has_lot_history
        ):
            from quant_next.accounting.position_history import PositionHistoryIncompleteError
            raise PositionHistoryIncompleteError(
                "NAV requires verified point-in-time position quantities when "
                "as_of differs from the ledger valuation date and tax-lot history "
                "exists; supply position_quantities or use "
                "calculate_nav_from_position_history"
            )
        if position_quantities is None:
            quantities = {
                lot.security_id: Decimal(
                    self.tax_lot_ledger.get_total_position(lot.security_id)
                )
                for lot in self.tax_lot_ledger._lots.values()
            }
        else:
            quantities = dict(position_quantities)
        for security_id, quantity in quantities.items():
            if not isinstance(security_id, UUID):
                raise TypeError("position quantity keys must be canonical UUIDs")
            if not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity < 0:
                raise ValueError("position quantities must be finite non-negative Decimals")
        securities_with_positions = {
            security_id for security_id, quantity in quantities.items() if quantity > 0
        }

        missing: List[UUID] = []
        for security_id in sorted(securities_with_positions, key=str):
            quantity = quantities[security_id]
            if quantity > 0:
                price = security_prices.get(security_id)
                if price is None:
                    missing.append(security_id)
                    continue
                
                market_value = quantity * price
                securities_value += market_value
                position_count += 1
        
        if missing and not allow_incomplete:
            raise IncompleteValuationError(missing)
        
        # Calculate gross assets
        gross_assets = (
            cash_position.settled_cash +
            cash_position.unsettled_receivables +
            securities_value
        )
        
        # D2 accounting identity: restricted own-cash remains an ASSET
        # inside settled_cash (counted once); it reduces availability,
        # not net worth. Any real collateral liability must be booked
        # explicitly in liabilities, never by erasing the asset.
        nav = (
            gross_assets -
            cash_position.unsettled_payables -
            accrued_fees -
            tax_accruals
        )
        
        snapshot = NAVSnapshot(
            timestamp=datetime.combine(as_of, datetime.min.time()),
            settled_cash=cash_position.settled_cash,
            unsettled_receivables=cash_position.unsettled_receivables,
            unsettled_payables=cash_position.unsettled_payables,
            restricted_cash=cash_position.restricted_cash,
            securities_value=securities_value,
            gross_assets=gross_assets,
            accrued_fees=accrued_fees,
            tax_accruals=tax_accruals,
            nav=nav,
            position_count=position_count,
            valuation_complete=not missing,
            missing_price_securities=missing
        )
        
        if missing:
            logger.warning(
                f"INCOMPLETE valuation: {len(missing)} securities unpriced; "
                f"NAV {nav} excludes them"
            )
        logger.debug(f"NAV calculated: {nav} ({position_count} positions)")
        return snapshot
    

    def calculate_nav_from_position_history(
        self,
        as_of: date,
        security_prices: Dict[UUID, Decimal],
        position_history: PositionHistory,
        allow_incomplete: bool = False,
    ) -> NAVSnapshot:
        """Calculate historical NAV using verified point-in-time fill/action history.

        This is the preferred historical path. It refuses histories whose
        declared fill/corporate-action coverage is incomplete or unverified,
        then passes the resulting as-of quantities into the ordinary NAV
        calculator. It never substitutes today's mutable tax-lot quantities.
        """
        from quant_next.accounting.position_history import PositionHistoryIncompleteError

        if not isinstance(position_history, PositionHistory):
            raise TypeError("position_history must be a PositionHistory instance")
        history_snapshot = position_history.positions_as_of(
            as_of,
            require_complete=True,
        )
        if not history_snapshot.source_coverage_verified:
            raise PositionHistoryIncompleteError(
                "historical NAV requires verified position-history source coverage"
            )
        quantities = dict(history_snapshot.positions)
        return self.calculate_nav(
            as_of=as_of,
            security_prices=security_prices,
            allow_incomplete=allow_incomplete,
            position_quantities=quantities,
        )

    def _accruals_as_of(self, as_of: date) -> Tuple[Decimal, Decimal]:
        """Return the latest fee/tax accrual snapshot effective by as_of."""
        eligible = [
            (fees, taxes)
            for effective_date, fees, taxes in self._accrual_history
            if effective_date <= as_of
        ]
        return eligible[-1] if eligible else (Decimal("0"), Decimal("0"))

    def update_accruals(
        self,
        accrued_fees: Decimal,
        tax_accruals: Decimal,
        effective_date: Optional[date] = None,
    ) -> None:
        """Record a dated fee/tax accrual snapshot.

        If effective_date is omitted, the cash ledger must have a configured
        valuation date; otherwise the caller must provide the effective date
        explicitly. Undated accruals are never assigned an inferred clock.
        """
        for name, value in (
            ("accrued_fees", accrued_fees),
            ("tax_accruals", tax_accruals),
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be a finite non-negative Decimal")
        if effective_date is None:
            effective_date = self.cash_ledger.as_of
            if effective_date is None:
                raise ValueError(
                    "effective_date is required when the cash ledger has no configured valuation date"
                )
        if type(effective_date) is not date:
            raise TypeError("effective_date must be a datetime.date or None")
        if self._accrual_history and effective_date < self._accrual_history[-1][0]:
            raise ValueError("accrual snapshots must be recorded chronologically")
        self._accrual_history.append((effective_date, accrued_fees, tax_accruals))
        self._accrued_fees = accrued_fees
        self._tax_accruals = tax_accruals
    
    def validate_nav_components(self, nav_snapshot: NAVSnapshot) -> List[str]:
        """Validate NAV calculation components.
        
        Returns:
            List of validation errors (empty if valid)
        """
        errors = []
        
        # Verify NAV equation (D2 identity: restricted cash is an asset)
        expected_nav = (
            nav_snapshot.gross_assets -
            nav_snapshot.unsettled_payables -
            nav_snapshot.accrued_fees -
            nav_snapshot.tax_accruals
        )
        
        if not nav_snapshot.valuation_complete:
            errors.append(
                "Valuation incomplete: missing prices for "
                + ", ".join(str(s) for s in nav_snapshot.missing_price_securities)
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
