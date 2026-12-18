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
    
    def check_cash_reserve(
        self,
        limit: RiskLimit,
        nav: Decimal,
        proposed_order_value: Decimal = Decimal("0"),
        pending_buy_value: Decimal = Decimal("0"),
        proposed_price: Optional[Decimal] = None,
    ) -> CheckResult:
        """Check cash reserve after all already-pending and proposed buys.

        Pending buy orders are not yet reflected in the cash ledger. Their
        marked notional and the proposed order must therefore be deducted
        before testing the minimum reserve. Fees are checked by the execution
        fee model at fill time and are not estimated here.
        """
        if nav <= 0:
            return CheckResult(
                passed=False,
                limit=limit,
                current_value=Decimal("0"),
                threshold=limit.threshold,
                breach_amount=Decimal("0"),
                message="Cannot check cash reserve: NAV is zero or negative",
                max_approved_quantity=Decimal("0"),
            )
        for name, value in (
            ("proposed_order_value", proposed_order_value),
            ("pending_buy_value", pending_buy_value),
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be a finite non-negative Decimal")
        if proposed_price is not None and (
            not isinstance(proposed_price, Decimal)
            or not proposed_price.is_finite()
            or proposed_price <= 0
        ):
            raise ValueError("proposed_price must be a positive finite Decimal or None")

        available_cash = self.cash.get_position().available_cash
        post_commitment_cash = (
            available_cash - pending_buy_value - proposed_order_value
        )
        cash_pct = post_commitment_cash / nav
        passed = cash_pct >= limit.threshold
        breach = max(Decimal("0"), limit.threshold - cash_pct)
        max_quantity = None
        if proposed_price is not None:
            spendable_above_reserve = (
                available_cash - pending_buy_value - nav * limit.threshold
            )
            max_quantity = max(
                Decimal("0"),
                (spendable_above_reserve / proposed_price).to_integral_value(
                    rounding=ROUND_DOWN
                ),
            )

        return CheckResult(
            passed=passed,
            limit=limit,
            current_value=cash_pct,
            threshold=limit.threshold,
            breach_amount=breach,
            message=(
                f"Post-commitment cash reserve {cash_pct:.2%} "
                f"(available={available_cash}, pending_buys={pending_buy_value}, "
                f"proposed_buy={proposed_order_value}) vs minimum {limit.threshold:.2%}"
            ),
            max_approved_quantity=max_quantity,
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
                                pending_buy_qty: Decimal = Decimal("0"),
                                stressed_adv: Optional[Decimal] = None,
                                pending_buy_value: Decimal = Decimal("0"),
                                ) -> List[CheckResult]:
        """Run applicable pre-trade checks, including committed cash usage."""
        results = []
        proposed_value = quantity * price if side == "buy" else Decimal("0")

        if (
            not isinstance(pending_buy_value, Decimal)
            or not pending_buy_value.is_finite()
            or pending_buy_value < 0
        ):
            raise ValueError("pending_buy_value must be a finite non-negative Decimal")

        for limit in limits:
            if not limit.is_active_at(datetime.utcnow()):
                continue

            if limit.limit_type == LimitType.POSITION_SIZE and side == "buy":
                result = self.check_position_size(
                    security_id, quantity, price, limit, nav
                )
                results.append(result)

            elif limit.limit_type == LimitType.CASH_RESERVE and side == "buy":
                result = self.check_cash_reserve(
                    limit,
                    nav,
                    proposed_order_value=proposed_value,
                    pending_buy_value=pending_buy_value,
                    proposed_price=price,
                )
                results.append(result)

            elif limit.limit_type == LimitType.LIQUIDITY_DAYS and stressed_adv is not None:
                result = self.check_liquidity_days(
                    security_id, quantity, stressed_adv,
                    Decimal("0.10"), limit
                )
                results.append(result)

        if side == "buy":
            # Submitted-but-unfilled buys do not yet debit the cash ledger.
            # Reserve their marked notional before authorizing another order.
            required = proposed_value + pending_buy_value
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
