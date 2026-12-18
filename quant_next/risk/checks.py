"""Individual risk check implementations."""

from decimal import Decimal, ROUND_DOWN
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
    # Highest whole-share quantity that remains strictly below the limit.
    # None means this check does not provide a quantity-clipping recommendation.
    max_approved_quantity: Optional[Decimal] = None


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
    
    @staticmethod
    def _max_quantity_below_limit(nav: Decimal, threshold: Decimal,
                                  price: Decimal, current_qty: Decimal,
                                  pending_qty: Decimal = Decimal('0')) -> Decimal:
        """Return the largest whole-share addition strictly below a value limit."""
        if nav <= 0 or threshold <= 0 or price <= 0:
            return Decimal('0')
        remaining = (nav * threshold / price) - current_qty - pending_qty
        if remaining <= 0:
            return Decimal('0')
        quantity = remaining.to_integral_value(rounding=ROUND_DOWN)
        # Limits use strict inequality. A quantity exactly on the boundary is
        # not safe, so step down by one whole share when required.
        while quantity > 0 and (current_qty + pending_qty + quantity) * price >= nav * threshold:
            quantity -= Decimal('1')
        return max(Decimal('0'), quantity)

    def check_position_size(self, security_id: UUID, 
                           proposed_quantity: Decimal,
                           proposed_price: Decimal,
                           limit: RiskLimit,
                           nav: Decimal) -> CheckResult:
        """Check position size limit.
        
        Uses strict inequality: position must be BELOW the threshold,
        not merely at it. Being exactly at the limit counts as a breach.
        """
        if nav <= 0:
            return CheckResult(
                passed=False,
                limit=limit,
                current_value=Decimal('0'),
                threshold=limit.threshold,
                breach_amount=Decimal('0'),
                message="Cannot check position size: NAV is zero or negative",
                max_approved_quantity=Decimal('0')
            )
        
        current_qty = self.tax_lots.get_total_position(security_id)
        current_value = current_qty * proposed_price
        new_value = current_value + (proposed_quantity * proposed_price)
        position_pct = new_value / nav
        
        passed = position_pct < limit.threshold
        breach = max(Decimal('0'), position_pct - limit.threshold)
        
        return CheckResult(
            passed=passed,
            limit=limit,
            current_value=position_pct,
            threshold=limit.threshold,
            breach_amount=breach,
            message=f"Position {position_pct:.2%} vs limit {limit.threshold:.2%}",
            max_approved_quantity=self._max_quantity_below_limit(
                nav, limit.threshold, proposed_price, current_qty
            )
        )
    
    def check_cash_reserve(self, limit: RiskLimit, nav: Decimal) -> CheckResult:
        """Check minimum cash reserve."""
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
        """Check if sufficient buying power exists."""
        buying_power = self.cash.get_buying_power()
        passed = buying_power >= required_amount
        
        if limit is None:
            from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity
            from uuid import uuid4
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
        
        Uses strict inequality: exposure must be BELOW the threshold.
        """
        if nav <= 0:
            return CheckResult(
                passed=False, limit=limit,
                current_value=Decimal('0'), threshold=limit.threshold,
                breach_amount=Decimal('0'),
                message="Cannot check exposure: NAV is zero or negative",
                max_approved_quantity=Decimal('0')
            )
        
        current_qty = self.tax_lots.get_total_position(security_id)
        total_qty = current_qty + pending_buy_qty + proposed_additional_qty
        total_value = total_qty * price
        exposure_pct = total_value / nav
        
        passed = exposure_pct < limit.threshold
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
            ),
            max_approved_quantity=self._max_quantity_below_limit(
                nav, limit.threshold, price, current_qty, pending_buy_qty
            )
        )
    
    def check_liquidity_days(self, security_id: UUID,
                            quantity: Decimal,
                            stressed_adv: Decimal,
                            max_participation: Decimal,
                            limit: RiskLimit) -> CheckResult:
        """Check days-to-exit under stressed liquidity."""
        if stressed_adv <= 0:
            return CheckResult(
                passed=False,
                limit=limit,
                current_value=Decimal('999'),
                threshold=limit.threshold,
                breach_amount=Decimal('999'),
                message=f"No liquidity data for {security_id}"
            )
        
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
                                side: str,
                                quantity: Decimal,
                                price: Decimal,
                                limits: List[RiskLimit],
                                nav: Decimal,
                                pending_buy_qty: Decimal = Decimal('0'),
                                stressed_adv: Optional[Decimal] = None
                                ) -> List[CheckResult]:
        """Run all applicable pre-trade checks."""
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
                    Decimal('0.10'), limit
                )
                results.append(result)
        
        if side == 'buy':
            required = quantity * price
            bp_result = self.check_buying_power(required)
            results.append(bp_result)
        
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


from datetime import datetime
