"""Independent risk authority with non-overridable veto."""

from datetime import datetime
from decimal import Decimal
from typing import Optional, List, Dict, Tuple
from uuid import UUID
import logging

from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity, DefaultLimits
from quant_next.risk.events import (
    RiskEvent, RiskEventType, RiskAction, RiskEventLogger
)
from quant_next.risk.checks import RiskChecker, CheckResult
from quant_next.execution.events import OrderSide, OrderState
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator
from quant_next.core.exceptions import RiskAuthorityError

logger = logging.getLogger(__name__)


class RiskAuthorization:
    """Result of risk authorization request.
    
    Immutable record of risk decision.
    """
    
    def __init__(self, authorized: bool, order_id: UUID,
                original_quantity: Decimal, approved_quantity: Decimal,
                reason: str, event_id: UUID, checks: List[CheckResult]):
        self.authorized = authorized
        self.order_id = order_id
        self.original_quantity = original_quantity
        self.approved_quantity = approved_quantity
        self.reason = reason
        self.event_id = event_id
        self.checks = checks
        self.timestamp = datetime.utcnow()
    
    @property
    def is_modified(self) -> bool:
        """Check if quantity was modified."""
        return self.approved_quantity != self.original_quantity
    
    @property
    def is_rejected(self) -> bool:
        """Check if order was rejected."""
        return not self.authorized


class RiskAuthority:
    """Independent risk authority with supreme veto power.
    
    This component CANNOT be overridden by:
    - Strategy modules
    - Allocation algorithms
    - AI agents
    - Configuration changes at runtime
    - Any other system component
    
    Risk limits can only be changed through explicit approval
    process with versioning and audit trail.
    
    Key invariants:
    - Every order must pass through risk authority before execution
    - Rejections cannot be overridden
    - Modifications reduce quantity, never increase
    - All decisions are logged immutably
    - Drawdown controls are non-absorbing (have recovery path)
    """
    
    def __init__(self, tax_lots: TaxLotLedger, cash_ledger: CashLedger,
                nav_calculator: NAVCalculator,
                initial_limits: Optional[List[RiskLimit]] = None):
        self.tax_lots = tax_lots
        self.cash = cash_ledger
        self.nav_calc = nav_calculator
        
        # Initialize checker and logger
        self.checker = RiskChecker(tax_lots, cash_ledger, nav_calculator)
        self.event_logger = RiskEventLogger()
        
        # Load limits
        self._limits: Dict[UUID, RiskLimit] = {}
        if initial_limits:
            for limit in initial_limits:
                self._limits[limit.limit_id] = limit
        else:
            # Use defaults
            for limit in DefaultLimits().to_risk_limits():
                self._limits[limit.limit_id] = limit
        
        # State tracking
        self._is_halted = False
        self._halt_reason = ""
        self._peak_nav = Decimal('0')
        self._current_drawdown = Decimal('0')
        
        logger.info(f"RiskAuthority initialized with {len(self._limits)} limits")
    
    def authorize_order(self, order_state: OrderState,
                       current_price: Decimal,
                       stressed_adv: Optional[Decimal] = None
                       ) -> RiskAuthorization:
        """Authorize an order for execution.
        
        This is the PRIMARY entry point for risk checks.
        No order should execute without passing through this method.
        
        Args:
            order_state: Current order state
            current_price: Current market price
            stressed_adv: Stressed ADV for liquidity checks
            
        Returns:
            RiskAuthorization with decision and details
        """
        # Check if system is halted
        if self._is_halted:
            return self._create_rejection(
                order_state, Decimal('0'),
                f"System halted: {self._halt_reason}"
            )
        
        # Only check buy orders for pre-trade risk
        # Sells are generally allowed (risk-reducing) except in special cases
        if order_state.side == OrderSide.SELL:
            return self._authorize_sell(order_state)
        
        # Get active limits
        active_limits = [
            limit for limit in self._limits.values()
            if limit.is_active_at(datetime.utcnow())
        ]
        
        # Calculate current NAV
        # Note: In production, this would use actual market prices
        nav = self._estimate_nav(current_price)
        
        # Get pending buy exposure
        pending_qty = self._get_pending_buy_quantity(order_state.security_id)
        
        # Run all checks
        check_results = self.checker.run_all_pre_trade_checks(
            security_id=order_state.security_id,
            side='buy',
            quantity=order_state.remaining_quantity,
            price=current_price,
            limits=active_limits,
            nav=nav,
            pending_buy_qty=pending_qty,
            stressed_adv=stressed_adv
        )
        
        # Evaluate results
        hard_failures = [
            r for r in check_results
            if not r.passed and r.limit.severity == LimitSeverity.HARD
        ]
        
        critical_failures = [
            r for r in check_results
            if not r.passed and r.limit.severity == LimitSeverity.CRITICAL
        ]
        
        soft_failures = [
            r for r in check_results
            if not r.passed and r.limit.severity == LimitSeverity.SOFT
        ]
        
        warnings = [
            r for r in check_results
            if not r.passed and r.limit.severity == LimitSeverity.WARNING
        ]
        
        # Handle critical failures - emergency halt
        if critical_failures:
            self._trigger_halt(critical_failures[0].message)
            return self._create_rejection(
                order_state, Decimal('0'),
                f"CRITICAL: {critical_failures[0].message}"
            )
        
        # Handle hard failures - reject
        if hard_failures:
            failure_msgs = "; ".join(r.message for r in hard_failures)
            self._log_breach(order_state, hard_failures)
            return self._create_rejection(
                order_state, Decimal('0'),
                f"HARD LIMIT BREACH: {failure_msgs}"
            )
        
        # Handle soft failures - modify quantity
        if soft_failures:
            reduced_qty = self._calculate_reduced_quantity(
                order_state.remaining_quantity, soft_failures
            )
            if reduced_qty <= 0:
                return self._create_rejection(
                    order_state, Decimal('0'),
                    "SOFT LIMIT: Quantity reduced to zero"
                )
            
            self._log_breach(order_state, soft_failures, modified=True)
            return self._create_approval(
                order_state, reduced_qty,
                f"Modified due to soft limits",
                check_results
            )
        
        # Log warnings but approve
        if warnings:
            self._log_warnings(order_state, warnings)
        
        # All checks passed
        self._log_approval(order_state, check_results)
        return self._create_approval(
            order_state, order_state.remaining_quantity,
            "All checks passed",
            check_results
        )
    
    def _authorize_sell(self, order_state: OrderState) -> RiskAuthorization:
        """Authorize a sell order.
        
        Sells are generally allowed as they reduce risk.
        Exceptions: reconciliation breaks, system halt.
        """
        # Even sells are blocked during halt
        if self._is_halted:
            return self._create_rejection(
                order_state, Decimal('0'),
                f"System halted: {self._halt_reason}"
            )
        
        # Verify we have the position to sell
        current_position = self.tax_lots.get_total_position(order_state.security_id)
        if order_state.remaining_quantity > current_position:
            return self._create_rejection(
                order_state, Decimal('0'),
                f"Insufficient position: have {current_position}, "
                f"trying to sell {order_state.remaining_quantity}"
            )
        
        # Approve sell
        event = RiskEvent(
            event_id=UUID(int=0),  # Will be assigned
            event_type=RiskEventType.ORDER_APPROVED,
            timestamp=datetime.utcnow(),
            action=RiskAction.APPROVE,
            order_id=order_state.order_id,
            security_id=order_state.security_id,
            reason="Sell order approved (risk-reducing)"
        )
        # Fix: create proper event with uuid
        event = RiskEvent(
            event_id=UUID(int=hash((str(order_state.order_id), 'sell_approve'))),
            event_type=RiskEventType.ORDER_APPROVED,
            timestamp=datetime.utcnow(),
            action=RiskAction.APPROVE,
            order_id=order_state.order_id,
            security_id=order_state.security_id,
            reason="Sell order approved (risk-reducing)"
        )
        self.event_logger.log_event(event)
        
        return RiskAuthorization(
            authorized=True,
            order_id=order_state.order_id,
            original_quantity=order_state.remaining_quantity,
            approved_quantity=order_state.remaining_quantity,
            reason="Sell approved",
            event_id=event.event_id,
            checks=[]
        )
    
    def update_drawdown(self, current_nav: Decimal) -> None:
        """Update drawdown tracking.
        
        Called periodically to monitor portfolio drawdown.
        Non-absorbing: has explicit recovery path.
        
        Args:
            current_nav: Current portfolio NAV
        """
        if current_nav > self._peak_nav:
            self._peak_nav = current_nav
            self._current_drawdown = Decimal('0')
            return
        
        if self._peak_nav > 0:
            self._current_drawdown = (self._peak_nav - current_nav) / self._peak_nav
        else:
            self._current_drawdown = Decimal('0')
        
        # Check against drawdown limit
        dd_limit = self._get_limit(LimitType.DRAWDOWN)
        if dd_limit and self._current_drawdown >= dd_limit.threshold:
            if dd_limit.severity == LimitSeverity.CRITICAL:
                self._trigger_halt(
                    f"Drawdown {self._current_drawdown:.2%} exceeds "
                    f"critical limit {dd_limit.threshold:.2%}"
                )
            elif dd_limit.severity == LimitSeverity.HARD:
                logger.warning(
                    f"Drawdown {self._current_drawdown:.2%} exceeds "
                    f"hard limit {dd_limit.threshold:.2%}"
                )
                # Log event but don't halt for hard (only critical halts)
                event = RiskEvent(
                    event_id=UUID(int=hash(('drawdown', str(datetime.utcnow())))),
                    event_type=RiskEventType.DRAWDOWN_TRIGGERED,
                    timestamp=datetime.utcnow(),
                    action=RiskAction.WARN,
                    current_value=self._current_drawdown,
                    threshold_value=dd_limit.threshold,
                    reason=f"Drawdown limit breached: {self._current_drawdown:.2%}"
                )
                self.event_logger.log_event(event)
    
    def resume_after_drawdown(self, reason: str, approved_by: str) -> bool:
        """Resume trading after drawdown halt.
        
        Explicit recovery path - not automatic.
        
        Args:
            reason: Reason for resuming
            approved_by: Who approved resumption
            
        Returns:
            True if resumed successfully
        """
        if not self._is_halted:
            logger.warning("Resume called but system not halted")
            return False
        
        self._is_halted = False
        self._halt_reason = ""
        
        event = RiskEvent(
            event_id=UUID(int=hash(('resume', str(datetime.utcnow())))),
            event_type=RiskEventType.DRAWDOWN_RECOVERY,
            timestamp=datetime.utcnow(),
            action=RiskAction.APPROVE,
            reason=f"Resumed by {approved_by}: {reason}",
            metadata={'approved_by': approved_by}
        )
        self.event_logger.log_event(event)
        
        logger.info(f"Risk authority resumed by {approved_by}")
        return True
    
    def emergency_halt(self, reason: str) -> None:
        """Trigger emergency halt.
        
        Blocks ALL new risk. Existing positions remain.
        Only explicit resume can clear this.
        """
        self._trigger_halt(reason)
        
        event = RiskEvent(
            event_id=UUID(int=hash(('emergency', str(datetime.utcnow())))),
            event_type=RiskEventType.EMERGENCY_HALT,
            timestamp=datetime.utcnow(),
            action=RiskAction.HALT,
            reason=reason
        )
        self.event_logger.log_event(event)
    
    def _trigger_halt(self, reason: str) -> None:
        """Internal halt trigger."""
        self._is_halted = True
        self._halt_reason = reason
        logger.critical(f"RISK AUTHORITY HALT: {reason}")
    
    def _get_pending_buy_quantity(self, security_id: UUID) -> Decimal:
        """Get pending buy quantity for a security."""
        # This would integrate with OrderManager in production
        # For now, return zero as placeholder
        return Decimal('0')
    
    def _estimate_nav(self, current_price: Decimal) -> Decimal:
        """Estimate current NAV.
        
        Simplified for now. In production, uses full NAV calculator
        with real-time prices.
        """
        cash = self.cash.get_position().settled_cash
        # Add estimated securities value
        # This is a placeholder - real implementation needs price feed
        return max(cash, Decimal('1'))  # Avoid division by zero
    
    def _get_limit(self, limit_type: LimitType) -> Optional[RiskLimit]:
        """Get active limit of specified type."""
        now = datetime.utcnow()
        for limit in self._limits.values():
            if limit.limit_type == limit_type and limit.is_active_at(now):
                return limit
        return None
    
    def _calculate_reduced_quantity(self, original: Decimal,
                                   failures: List[CheckResult]) -> Decimal:
        """Calculate reduced quantity for soft limit breaches."""
        # Find the most restrictive breach
        max_reduction_ratio = Decimal('1')
        
        for result in failures:
            if result.threshold > 0:
                ratio = result.threshold / result.current_value
                max_reduction_ratio = min(max_reduction_ratio, ratio)
        
        reduced = original * max_reduction_ratio
        return max(Decimal('0'), reduced.quantize(Decimal('1')))
    
    def _create_approval(self, order_state: OrderState,
                        approved_qty: Decimal, reason: str,
                        checks: List[CheckResult]) -> RiskAuthorization:
        """Create approval authorization."""
        event = RiskEvent(
            event_id=UUID(int=hash((str(order_state.order_id), 'approve', str(datetime.utcnow())))),
            event_type=RiskEventType.ORDER_APPROVED,
            timestamp=datetime.utcnow(),
            action=RiskAction.APPROVE if approved_qty == order_state.remaining_quantity else RiskAction.MODIFY,
            order_id=order_state.order_id,
            security_id=order_state.security_id,
            reason=reason
        )
        self.event_logger.log_event(event)
        
        return RiskAuthorization(
            authorized=True,
            order_id=order_state.order_id,
            original_quantity=order_state.remaining_quantity,
            approved_quantity=approved_qty,
            reason=reason,
            event_id=event.event_id,
            checks=checks
        )
    
    def _create_rejection(self, order_state: OrderState,
                         approved_qty: Decimal, reason: str) -> RiskAuthorization:
        """Create rejection authorization."""
        event = RiskEvent(
            event_id=UUID(int=hash((str(order_state.order_id), 'reject', str(datetime.utcnow())))),
            event_type=RiskEventType.ORDER_REJECTED,
            timestamp=datetime.utcnow(),
            action=RiskAction.REJECT,
            order_id=order_state.order_id,
            security_id=order_state.security_id,
            reason=reason
        )
        self.event_logger.log_event(event)
        
        return RiskAuthorization(
            authorized=False,
            order_id=order_state.order_id,
            original_quantity=order_state.remaining_quantity,
            approved_quantity=Decimal('0'),
            reason=reason,
            event_id=event.event_id,
            checks=[]
        )
    
    def _log_breach(self, order_state: OrderState,
                   failures: List[CheckResult],
                   modified: bool = False) -> None:
        """Log limit breach events."""
        event_type = (
            RiskEventType.LIMIT_BREACH_SOFT if modified
            else RiskEventType.LIMIT_BREACH_HARD
        )
        
        for result in failures:
            event = RiskEvent(
                event_id=UUID(int=hash((str(order_state.order_id), result.limit.limit_id, str(datetime.utcnow())))),
                event_type=event_type,
                timestamp=datetime.utcnow(),
                action=RiskAction.MODIFY if modified else RiskAction.REJECT,
                order_id=order_state.order_id,
                security_id=order_state.security_id,
                limit_id=result.limit.limit_id,
                limit_type=result.limit.limit_type,
                current_value=result.current_value,
                threshold_value=result.threshold,
                breach_amount=result.breach_amount,
                reason=result.message
            )
            self.event_logger.log_event(event)
    
    def _log_warnings(self, order_state: OrderState,
                     warnings: List[CheckResult]) -> None:
        """Log warning events."""
        for result in warnings:
            event = RiskEvent(
                event_id=UUID(int=hash((str(order_state.order_id), 'warn', str(datetime.utcnow())))),
                event_type=RiskEventType.LIMIT_BREACH_WARNING,
                timestamp=datetime.utcnow(),
                action=RiskAction.WARN,
                order_id=order_state.order_id,
                security_id=order_state.security_id,
                limit_id=result.limit.limit_id,
                limit_type=result.limit.limit_type,
                current_value=result.current_value,
                threshold_value=result.threshold,
                reason=result.message
            )
            self.event_logger.log_event(event)
    
    def _log_approval(self, order_state: OrderState,
                     checks: List[CheckResult]) -> None:
        """Log successful approval."""
        event = RiskEvent(
            event_id=UUID(int=hash((str(order_state.order_id), 'pass', str(datetime.utcnow())))),
            event_type=RiskEventType.LIMIT_CHECK_PASSED,
            timestamp=datetime.utcnow(),
            action=RiskAction.APPROVE,
            order_id=order_state.order_id,
            security_id=order_state.security_id,
            reason="All pre-trade checks passed",
            metadata={'checks_passed': len(checks)}
        )
        self.event_logger.log_event(event)
    
    @property
    def is_halted(self) -> bool:
        """Check if risk authority is halted."""
        return self._is_halted
    
    @property
    def halt_reason(self) -> str:
        """Get halt reason."""
        return self._halt_reason
    
    @property
    def current_drawdown(self) -> Decimal:
        """Get current drawdown."""
        return self._current_drawdown
    
    def get_active_limits(self) -> List[RiskLimit]:
        """Get all currently active limits."""
        now = datetime.utcnow()
        return [l for l in self._limits.values() if l.is_active_at(now)]
    
    def get_event_statistics(self) -> Dict:
        """Get risk event statistics."""
        return self.event_logger.get_statistics()
