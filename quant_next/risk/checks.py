"""Individual risk check implementations."""

from decimal import Decimal
from typing import Optional, Dict, Tuple, List
from uuid import UUID
from dataclasses import dataclass
import logging

from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator

logger = logging.getLogger(__name__)


@dataclass
class CheckResult:
    """Result of a risk check.
    
    Attributes:
        passed: Whether check passed
        limit: The limit that was checked
        current_value: Current measured value
        threshold: Limit threshold
        breach_amount: Amount by which limit is breached (0 if passed)
        message: Human-readable result description
    """
    passed: bool
    limit: RiskLimit
    current_value: Decimal
    threshold: Decimal
    breach_amount: Decimal
    message: str


class RiskChecker:
    """Execute individual risk checks.
    
    Each check is independent and returns a CheckResult.
    Checks do not modify state; they only read and evaluate.
    """
    
    def __init__(self, tax_lots: TaxLotLedger, cash_ledger: CashLedger,
                nav_calculator: NAVCalculator):
        self.tax_lots = tax_lots
        self.cash = cash_ledger
        self.nav_calc = nav_calculator
    
    def check_position_size(self, security_id: UUID, 
                           proposed_quantity: Decimal,
                           proposed_price: Decimal,
                           limit: RiskLimit,
                           nav: Decimal) -> CheckResult:
        """Check position size limit.
        
        Args:
            security_id: Security being traded
            proposed_quantity: Quantity to add
            proposed_price: Price per unit
            limit: Position size limit
            nav: Current portfolio NAV
            
        Returns:
            CheckResult indicating pass/fail
        """
        if nav <= 0:
            return CheckResult(
                passed=False,
                limit=limit,
                current_value=Decimal('0'),
                threshold=limit.threshold,
                breach_amount=Decimal('0'),
                message="Cannot check position size: NAV is zero or negative"
            )
        
        # Current position value
        current_qty = self.tax_lots.get_total_position(security_id)
        current_value = current_qty * proposed_price  # Use proposed price for consistency
        
        # Proposed new position value
        new_value = current_value + (proposed_quantity * proposed_price)
        
        # Position as % of NAV
        position_pct = new_value / nav
        
        passed = position_pct <= limit.threshold
        breach = max(Decimal('0'), position_pct - limit.threshold)
        
        return CheckResult(
            passed=passed,
            limit=limit,
            current_value=position_pct,
            threshold=limit.threshold,
            breach_amount=breach,
            message=f"Position {position_pct:.2%} vs limit {limit.threshold:.2%}"
        )
    
    def check_cash_reserve(self, limit: RiskLimit, nav: Decimal) -> CheckResult:
        """Check minimum cash reserve.
        
        Args:
            limit: Cash reserve limit
            nav: Current portfolio NAV
            
        Returns:
            CheckResult
        """
        if nav <= 0:
            return CheckResult(
                passed=False,
                limit=limit,
                current_value=Decimal('0'),
                threshold=limit.threshold,
                breach_amount=Decimal('0'),
                message="Cannot check cash reserve: NAV is zero or negative"
            )
        
        cash_position = self.cash.get_position()
        available_cash = cash_position.available_cash
        cash_pct = available_cash / nav
        
        passed = cash_pct >= limit.threshold
        breach = max(Decimal('0'), limit.threshold - cash_pct)
        
        return CheckResult(
            passed=passed,
            limit=limit,
            current_value=cash_pct,
            threshold=limit.threshold,
            breach_amount=breach,
            message=f"Cash reserve {cash_pct:.2%} vs minimum {limit.threshold:.2%}"
        )
    
    def check_buying_power(self, required_amount: Decimal,
                          limit: Optional[RiskLimit] = None) -> CheckResult:
        """Check if sufficient buying power exists.
        
        Args:
            required_amount: Amount needed for purchase
            limit: Optional limit reference
            
        Returns:
            CheckResult
        """
        buying_power = self.cash.get_buying_power()
        passed = buying_power >= required_amount
        
        # Create a pseudo-limit if none provided
        if limit is None:
            from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity
            from uuid import uuid4
            from datetime import datetime
            limit = RiskLimit(
                limit_id=uuid4(),
                limit_type=LimitType.GROSS_EXPOSURE,
                threshold=buying_power,
                severity=LimitSeverity.HARD,
                scope='portfolio',
                description="Buying power check"
            )
        
        breach = max(Decimal('0'), required_amount - buying_power)
        
        return CheckResult(
            passed=passed,
            limit=limit,
            current_value=buying_power,
            threshold=required_amount,
            breach_amount=breach,
            message=f"Buying power {buying_power} vs required {required_amount}"
        )
    
    def check_pending_exposure(self, security_id: UUID,
                              pending_buy_qty: Decimal,
                              proposed_additional_qty: Decimal,
                              price: Decimal,
                              limit: RiskLimit,
                              nav: Decimal) -> CheckResult:
        """Check total exposure including pending buys.
        
        Critical: Pending buys count toward exposure at all
        reachable fill vertices.
        
        Args:
            security_id: Security being traded
            pending_buy_qty: Already pending buy quantity
            proposed_additional_qty: Additional quantity to add
            price: Price per unit
            limit: Position size limit
            nav: Current NAV
            
        Returns:
            CheckResult
        """
        if nav <= 0:
            return CheckResult(
                passed=False, limit=limit,
                current_value=Decimal('0'), threshold=limit.threshold,
                breach_amount=Decimal('0'),
                message="Cannot check exposure: NAV is zero or negative"
            )
        
        # Total exposure = current position + pending + proposed
        current_qty = self.tax_lots.get_total_position(security_id)
        total_qty = current_qty + pending_buy_qty + proposed_additional_qty
        total_value = total_qty * price
        exposure_pct = total_value / nav
        
        passed = exposure_pct <= limit.threshold
        breach = max(Decimal('0'), exposure_pct - limit.threshold)
        
        return CheckResult(
            passed=passed,
            limit=limit,
            current_value=exposure_pct,
            threshold=limit.threshold,
            breach_amount=breach,
            message=(
                f"Total exposure {exposure_pct:.2%} "
                f"(current={current_qty}, pending={pending_buy_qty}, "
                f"proposed={proposed_additional_qty}) vs limit {limit.threshold:.2%}"
            )
        )
    
    def check_liquidity_days(self, security_id: UUID,
                            quantity: Decimal,
                            stressed_adv: Decimal,
                            max_participation: Decimal,
                            limit: RiskLimit) -> CheckResult:
        """Check days-to-exit under stressed liquidity.
        
        Args:
            security_id: Security to check
            quantity: Position quantity
            stressed_adv: Stressed average daily volume
            max_participation: Max participation rate (e.g., 0.10 for 10%)
            limit: Liquidity days limit
            
        Returns:
            CheckResult
        """
        if stressed_adv <= 0:
            return CheckResult(
                passed=False,
                limit=limit,
                current_value=Decimal('999'),
                threshold=limit.threshold,
                breach_amount=Decimal('999'),
                message=f"No liquidity data for {security_id}"
            )
        
        # Days to exit = quantity / (ADV * participation_rate)
        daily_exit_capacity = stressed_adv * max_participation
        days_to_exit = quantity / daily_exit_capacity if daily_exit_capacity > 0 else Decimal('999')
        
        passed = days_to_exit <= limit.threshold
        breach = max(Decimal('0'), days_to_exit - limit.threshold)
        
        return CheckResult(
            passed=passed,
            limit=limit,
            current_value=days_to_exit,
            threshold=limit.threshold,
            breach_amount=breach,
            message=f"Days to exit {days_to_exit:.1f} vs limit {limit.threshold}"
        )
    
    def run_all_pre_trade_checks(self, security_id: UUID,
                                side: str,  # 'buy' or 'sell'
                                quantity: Decimal,
                                price: Decimal,
                                limits: List[RiskLimit],
                                nav: Decimal,
                                pending_buy_qty: Decimal = Decimal('0'),
                                stressed_adv: Optional[Decimal] = None
                                ) -> List[CheckResult]:
        """Run all applicable pre-trade checks.
        
        Args:
            security_id: Security being traded
            side: 'buy' or 'sell'
            quantity: Trade quantity
            price: Trade price
            limits: Active risk limits
            nav: Current NAV
            pending_buy_qty: Existing pending buy quantity
            stressed_adv: Stressed ADV for liquidity check
            
        Returns:
            List of CheckResults
        """
        results = []
        
        for limit in limits:
            if not limit.is_active_at(datetime.utcnow()):
                continue
            
            if limit.limit_type == LimitType.POSITION_SIZE and side == 'buy':
                result = self.check_position_size(
                    security_id, quantity, price, limit, nav
                )
                results.append(result)
            
            elif limit.limit_type == LimitType.CASH_RESERVE and side == 'buy':
                result = self.check_cash_reserve(limit, nav)
                results.append(result)
            
            elif limit.limit_type == LimitType.LIQUIDITY_DAYS and stressed_adv:
                result = self.check_liquidity_days(
                    security_id, quantity, stressed_adv,
                    Decimal('0.10'), limit  # 10% participation default
                )
                results.append(result)
        
        # Always check buying power for buys
        if side == 'buy':
            required = quantity * price
            bp_result = self.check_buying_power(required)
            results.append(bp_result)
        
        # Check pending exposure for buys
        if side == 'buy':
            for limit in limits:
                if limit.limit_type == LimitType.POSITION_SIZE:
                    result = self.check_pending_exposure(
                        security_id, pending_buy_qty, quantity,
                        price, limit, nav
                    )
                    results.append(result)
                    break
        
        return results


# Import datetime here to avoid circular imports
from datetime import datetime
