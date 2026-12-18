"""Independent risk authority with non-overridable veto."""

from datetime import datetime, date
from decimal import Decimal, ROUND_FLOOR
from typing import Optional, List, Dict, Tuple
from dataclasses import dataclass, field
from uuid import UUID, uuid4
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


@dataclass(frozen=True)
class RiskAuthorization:
    """Immutable result of a risk authorization decision."""

    authorized: bool
    order_id: UUID
    original_quantity: Decimal
    approved_quantity: Decimal
    reason: str
    event_id: UUID
    checks: Tuple[CheckResult, ...]
    timestamp: datetime = field(default_factory=datetime.utcnow)

    def __post_init__(self) -> None:
        # Copy caller-owned lists so a decision cannot be altered indirectly.
        object.__setattr__(self, "checks", tuple(self.checks))

    @property
    def is_modified(self) -> bool:
        return self.approved_quantity != self.original_quantity

    @property
    def is_rejected(self) -> bool:
        return not self.authorized


class RiskAuthority:
    """Independent risk authority with supreme veto power."""
    
    def __init__(self, tax_lots: TaxLotLedger, cash_ledger: CashLedger,
                nav_calculator: NAVCalculator,
                initial_limits: Optional[List[RiskLimit]] = None):
        self.tax_lots = tax_lots
        self.cash = cash_ledger
        self.nav_calc = nav_calculator
        self.checker = RiskChecker(tax_lots, cash_ledger, nav_calculator)
        self.event_logger = RiskEventLogger()
        
        self._limits: Dict[UUID, RiskLimit] = {}
        if initial_limits:
            for limit in initial_limits:
                self._limits[limit.limit_id] = limit
        else:
            for limit in DefaultLimits().to_risk_limits():
                self._limits[limit.limit_id] = limit
        
        self._is_halted = False
        self._halt_reason = ""
        self._peak_nav = Decimal('0')
        self._current_drawdown = Decimal('0')
        
        logger.info(f"RiskAuthority initialized with {len(self._limits)} limits")
    
    def _marked_pending_buys(
        self,
        security_prices: Optional[Dict[UUID, Decimal]],
        exclude_order_id: Optional[UUID] = None,
    ) -> Tuple[List[Tuple[UUID, Decimal, Decimal, Decimal]], List[UUID]]:
        """Return active buy commitments marked at the current decision prices.

        The order state intentionally does not own a market price. Use the
        current supplied mark for each pending instrument; missing marks are
        reported to the caller and cause portfolio-limit checks to fail closed.
        """
        manager = getattr(self, "order_manager", None)
        if manager is None:
            return [], []
        prices = dict(security_prices or {})
        marked: List[Tuple[UUID, Decimal, Decimal, Decimal]] = []
        missing: List[UUID] = []
        limit_prices = getattr(self, "order_limit_prices", {})
        limit_price_getter = getattr(manager, "get_order_limit_price", None)
        for order in manager.get_active_orders():
            if (
                order.order_id == exclude_order_id
                or not order.is_active
                or order.side != OrderSide.BUY
                or order.remaining_quantity <= 0
            ):
                continue
            mark = prices.get(order.security_id)
            if mark is None:
                missing.append(order.security_id)
                continue
            # Read the immutable creation event first. The in-memory map is
            # only a compatibility fallback for lightweight test/legacy
            # managers and is not authoritative across process restarts.
            limit_price = (
                limit_price_getter(order.order_id)
                if callable(limit_price_getter)
                else limit_prices.get(order.order_id)
            )
            # Reserve the larger of the current mark and a buy limit price so
            # cash checks cannot understate an outstanding limit commitment.
            cash_reference_price = (
                max(mark, limit_price)
                if isinstance(limit_price, Decimal)
                and limit_price.is_finite()
                and limit_price > 0
                else mark
            )
            marked.append((
                order.security_id,
                order.remaining_quantity,
                mark,
                cash_reference_price,
            ))
        return marked, missing

    def _portfolio_limit_checks(
        self,
        *,
        limits: List[RiskLimit],
        nav: Decimal,
        order_state: OrderState,
        current_price: Decimal,
        security_prices: Optional[Dict[UUID, Decimal]],
        pending_buys: List[Tuple[UUID, Decimal, Decimal, Decimal]],
        missing_pending_marks: List[UUID],
        sector_by_security: Optional[Dict[UUID, str]],
    ) -> List[CheckResult]:
        """Independently recheck portfolio gross and sector exposure.

        These checks deliberately recompute exposure from accounting lots and
        live pending orders. Optimizer constraints are not treated as risk
        authorization. Unknown sector labels share one UNCLASSIFIED bucket,
        so missing metadata cannot create a fresh unbounded sector bucket.
        """
        results: List[CheckResult] = []
        if order_state.side != OrderSide.BUY:
            return results

        quantities: Dict[UUID, Decimal] = {}
        for lot in self.tax_lots._lots.values():
            if lot.remaining_quantity > 0:
                quantities[lot.security_id] = (
                    quantities.get(lot.security_id, Decimal("0"))
                    + lot.remaining_quantity
                )

        prices = dict(security_prices or {})
        held_values: Dict[UUID, Decimal] = {}
        missing_held_marks: List[UUID] = []
        for security_id, quantity in quantities.items():
            mark = prices.get(security_id)
            if mark is None:
                missing_held_marks.append(security_id)
            else:
                held_values[security_id] = quantity * mark

        missing_marks = sorted(set(missing_held_marks + missing_pending_marks), key=str)
        held_gross = sum(held_values.values(), Decimal("0"))
        pending_gross = sum(
            (quantity * mark for _, quantity, mark, _ in pending_buys),
            Decimal("0"),
        )
        proposed_value = order_state.remaining_quantity * current_price

        def rejected_check(limit: RiskLimit, reason: str) -> CheckResult:
            sentinel = limit.threshold + Decimal("1")
            return CheckResult(
                passed=False,
                limit=limit,
                current_value=sentinel,
                threshold=limit.threshold,
                breach_amount=Decimal("1"),
                message=reason,
                max_approved_quantity=Decimal("0"),
            )

        def sector_key(security_id: UUID) -> str:
            value = (sector_by_security or {}).get(security_id)
            if not isinstance(value, str) or not value.strip():
                return "UNCLASSIFIED"
            return value.strip().upper()

        candidate_sector = sector_key(order_state.security_id)
        for limit in limits:
            if not limit.is_active_at(datetime.utcnow()):
                continue

            if limit.limit_type == LimitType.GROSS_EXPOSURE:
                if nav <= 0:
                    results.append(rejected_check(limit, "Gross exposure cannot be checked: NAV is unavailable"))
                    continue
                if missing_marks:
                    results.append(rejected_check(
                        limit,
                        "Gross exposure cannot be checked because current marks are missing for: "
                        + ", ".join(str(item) for item in missing_marks[:10]),
                    ))
                    continue
                gross_ratio = (held_gross + pending_gross + proposed_value) / nav
                remaining_capacity = limit.threshold * nav - held_gross - pending_gross
                max_quantity = max(
                    Decimal("0"),
                    (remaining_capacity / current_price).to_integral_value(rounding=ROUND_FLOOR),
                )
                results.append(CheckResult(
                    passed=gross_ratio <= limit.threshold,
                    limit=limit,
                    current_value=gross_ratio,
                    threshold=limit.threshold,
                    breach_amount=max(Decimal("0"), gross_ratio - limit.threshold),
                    message=(
                        f"Gross exposure including holdings, pending buys and proposed order "
                        f"is {gross_ratio:.2%} vs limit {limit.threshold:.2%}"
                    ),
                    max_approved_quantity=max_quantity,
                ))

            elif limit.limit_type == LimitType.SECTOR_CONCENTRATION:
                if limit.scope_identifier:
                    target_sector = limit.scope_identifier.strip().upper()
                    # An unclassified candidate may belong to this scoped
                    # sector; count it conservatively instead of bypassing
                    # the check because its PIT label is missing.
                    if candidate_sector not in {target_sector, "UNCLASSIFIED"}:
                        continue
                else:
                    target_sector = candidate_sector

                if nav <= 0:
                    results.append(rejected_check(limit, "Sector exposure cannot be checked: NAV is unavailable"))
                    continue
                if missing_marks:
                    results.append(rejected_check(
                        limit,
                        "Sector exposure cannot be checked because current marks are missing for: "
                        + ", ".join(str(item) for item in missing_marks[:10]),
                    ))
                    continue

                held_sector = sum(
                    (value for security_id, value in held_values.items()
                     if sector_key(security_id) in {target_sector, "UNCLASSIFIED"}),
                    Decimal("0"),
                )
                pending_sector = sum(
                    (quantity * mark for security_id, quantity, mark, _ in pending_buys
                     if sector_key(security_id) in {target_sector, "UNCLASSIFIED"}),
                    Decimal("0"),
                )
                proposed_sector_value = (
                    proposed_value
                    if candidate_sector in {target_sector, "UNCLASSIFIED"}
                    else Decimal("0")
                )
                sector_ratio = (
                    held_sector + pending_sector + proposed_sector_value
                ) / nav
                remaining_capacity = (
                    limit.threshold * nav - held_sector - pending_sector
                )
                max_quantity = max(
                    Decimal("0"),
                    (remaining_capacity / current_price).to_integral_value(rounding="ROUND_FLOOR"),
                ) if candidate_sector in {target_sector, "UNCLASSIFIED"} else order_state.remaining_quantity
                results.append(CheckResult(
                    passed=sector_ratio <= limit.threshold,
                    limit=limit,
                    current_value=sector_ratio,
                    threshold=limit.threshold,
                    breach_amount=max(Decimal("0"), sector_ratio - limit.threshold),
                    message=(
                        f"Sector {target_sector} exposure including holdings, pending buys "
                        f"and proposed order is {sector_ratio:.2%} vs limit {limit.threshold:.2%}"
                    ),
                    max_approved_quantity=max_quantity,
                ))
        return results

    def authorize_order(self, order_state: OrderState,
                       current_price: Decimal,
                       stressed_adv: Optional[Decimal] = None,
                       security_prices: Optional[Dict[UUID, Decimal]] = None,
                       as_of: Optional[date] = None,
                       sector_by_security: Optional[Dict[UUID, str]] = None,
                       ) -> RiskAuthorization:
        """Authorize an order for execution."""
        # The authority is also a public boundary: reject malformed values
        # before comparing Decimals, reading ledgers, or emitting decisions.
        if not isinstance(order_state, OrderState):
            raise TypeError("order_state must be an OrderState")
        if not isinstance(order_state.order_id, UUID) or not isinstance(
            order_state.security_id, UUID
        ):
            raise TypeError("order and security IDs must be canonical UUIDs")
        if not isinstance(order_state.side, OrderSide):
            raise TypeError("order side must be an OrderSide")
        if (
            not isinstance(order_state.remaining_quantity, Decimal)
            or not order_state.remaining_quantity.is_finite()
            or order_state.remaining_quantity <= 0
        ):
            raise ValueError("order remaining quantity must be a positive finite Decimal")
        if (
            not isinstance(current_price, Decimal)
            or not current_price.is_finite()
            or current_price <= 0
        ):
            raise ValueError("current_price must be a positive finite Decimal")
        if stressed_adv is not None and (
            not isinstance(stressed_adv, Decimal)
            or not stressed_adv.is_finite()
            or stressed_adv <= 0
        ):
            raise ValueError("stressed_adv must be a positive finite Decimal or None")
        if as_of is not None and type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date or None")
        if sector_by_security is not None:
            if not isinstance(sector_by_security, dict):
                raise TypeError("sector_by_security must be a mapping keyed by instrument UUID")
            for sector_id, sector_name in sector_by_security.items():
                if not isinstance(sector_id, UUID):
                    raise TypeError("sector_by_security keys must be instrument UUIDs")
                if not isinstance(sector_name, str) or not sector_name.strip():
                    raise ValueError("sector classifications must be non-empty strings")
        if security_prices is not None:
            if not isinstance(security_prices, dict):
                raise TypeError("security_prices must be a mapping")
            for mark_id, mark_price in security_prices.items():
                if not isinstance(mark_id, UUID):
                    raise TypeError("security_prices keys must be instrument UUIDs")
                if (
                    not isinstance(mark_price, Decimal)
                    or not mark_price.is_finite()
                    or mark_price <= 0
                ):
                    raise ValueError("security_prices values must be positive finite Decimals")

        # A halt blocks new risk, not the reduction of existing risk. Sell
        # orders are separately constrained to currently owned quantity below.
        if self._is_halted and order_state.side != OrderSide.SELL:
            return self._create_rejection(
                order_state, Decimal('0'),
                f"System halted: {self._halt_reason}"
            )

        if order_state.side == OrderSide.SELL:
            return self._authorize_sell(order_state)
        
        active_limits = [
            limit for limit in self._limits.values()
            if limit.is_active_at(datetime.utcnow())
        ]
        
        nav = self._estimate_nav(
            current_price, order_state.security_id,
            security_prices=security_prices, as_of=as_of
        )
        pending_qty = self._get_pending_buy_quantity(
            order_state.security_id, exclude_order_id=order_state.order_id
        )
        
        # The current decision price is a valid mark for the candidate
        # security and may also be used to value earlier unfilled buys in that
        # same instrument. Other pending securities still require an explicit
        # current mark from the portfolio snapshot.
        pending_mark_prices = dict(security_prices or {})
        pending_mark_prices.setdefault(order_state.security_id, current_price)
        pending_buys, missing_pending_marks = self._marked_pending_buys(
            pending_mark_prices,
            exclude_order_id=order_state.order_id,
        )
        pending_buy_value = sum(
            (quantity * cash_price for _, quantity, _, cash_price in pending_buys),
            Decimal("0"),
        )
        if missing_pending_marks:
            # A pending buy without a current mark cannot safely contribute
            # to aggregate gross/sector exposure or be valued for buying
            # power. Do not make this conditional on an optional cash-reserve
            # or gross-exposure limit: the commitment exists regardless of
            # which portfolio limits an operator has configured.
            missing_ids = ", ".join(
                str(item) for item in missing_pending_marks[:10]
            )
            return self._create_rejection(
                order_state,
                Decimal("0"),
                "Cannot safely authorize a new buy: active pending buy "
                f"commitments lack current marks for {missing_ids}",
            )
        check_results = self.checker.run_all_pre_trade_checks(
            security_id=order_state.security_id,
            side='buy',
            quantity=order_state.remaining_quantity,
            price=current_price,
            limits=active_limits,
            nav=nav,
            pending_buy_qty=pending_qty,
            stressed_adv=stressed_adv,
            pending_buy_value=pending_buy_value,
        )
        check_results.extend(self._portfolio_limit_checks(
            limits=active_limits,
            nav=nav,
            order_state=order_state,
            current_price=current_price,
            security_prices=security_prices,
            pending_buys=pending_buys,
            missing_pending_marks=missing_pending_marks,
            sector_by_security=sector_by_security,
        ))

        hard_failures = [r for r in check_results
                        if not r.passed and r.limit.severity == LimitSeverity.HARD]
        critical_failures = [r for r in check_results
                            if not r.passed and r.limit.severity == LimitSeverity.CRITICAL]
        soft_failures = [r for r in check_results
                        if not r.passed and r.limit.severity == LimitSeverity.SOFT]
        warnings = [r for r in check_results
                   if not r.passed and r.limit.severity == LimitSeverity.WARNING]
        
        if critical_failures:
            self._trigger_halt(critical_failures[0].message)
            return self._create_rejection(
                order_state, Decimal('0'),
                f"CRITICAL: {critical_failures[0].message}"
            )
        
        if hard_failures:
            failure_msgs = "; ".join(r.message for r in hard_failures)
            self._log_breach(order_state, hard_failures)
            return self._create_rejection(
                order_state, Decimal('0'),
                f"HARD LIMIT BREACH: {failure_msgs}"
            )
        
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
        
        if warnings:
            self._log_warnings(order_state, warnings)
        
        self._log_approval(order_state, check_results)
        return self._create_approval(
            order_state, order_state.remaining_quantity,
            "All checks passed",
            check_results
        )
    
    def _authorize_sell(self, order_state: OrderState) -> RiskAuthorization:
        # During a halt, this is the only permitted order direction. It cannot
        # increase exposure because quantity is capped by the current position.
        current_position = self.tax_lots.get_total_position(order_state.security_id)
        pending_sell_quantity = self._get_pending_sell_quantity(
            order_state.security_id, exclude_order_id=order_state.order_id
        )
        available_to_sell = max(
            Decimal('0'), current_position - pending_sell_quantity
        )
        if order_state.remaining_quantity > available_to_sell:
            return self._create_rejection(
                order_state, Decimal('0'),
                f"Insufficient position after sell reservations: own {current_position}, "
                f"already reserved by active sells {pending_sell_quantity}, "
                f"available {available_to_sell}, trying to sell "
                f"{order_state.remaining_quantity}"
            )
        
        event = RiskEvent(
            event_id=uuid4(),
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
        if current_nav > self._peak_nav:
            self._peak_nav = current_nav
            self._current_drawdown = Decimal('0')
            return
        
        if self._peak_nav > 0:
            self._current_drawdown = (self._peak_nav - current_nav) / self._peak_nav
        else:
            self._current_drawdown = Decimal('0')
        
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
                event = RiskEvent(
                    event_id=uuid4(),
                    event_type=RiskEventType.DRAWDOWN_TRIGGERED,
                    timestamp=datetime.utcnow(),
                    action=RiskAction.WARN,
                    current_value=self._current_drawdown,
                    threshold_value=dd_limit.threshold,
                    reason=f"Drawdown limit breached: {self._current_drawdown:.2%}"
                )
                self.event_logger.log_event(event)
    
    def resume_after_drawdown(self, reason: str, approved_by: str) -> bool:
        if not self._is_halted:
            logger.warning("Resume called but system not halted")
            return False
        
        self._is_halted = False
        self._halt_reason = ""
        
        event = RiskEvent(
            event_id=uuid4(),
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
        self._trigger_halt(reason)
        event = RiskEvent(
            event_id=uuid4(),
            event_type=RiskEventType.EMERGENCY_HALT,
            timestamp=datetime.utcnow(),
            action=RiskAction.HALT,
            reason=reason
        )
        self.event_logger.log_event(event)
    
    def _trigger_halt(self, reason: str) -> None:
        self._is_halted = True
        self._halt_reason = reason
        logger.critical(f"RISK AUTHORITY HALT: {reason}")
    
    def _get_pending_buy_quantity(self, security_id: UUID,
                                 exclude_order_id: Optional[UUID] = None) -> Decimal:
        """Aggregate active pending buys, excluding the order under review."""
        manager = getattr(self, "order_manager", None)
        if manager is None:
            return Decimal('0')
        return manager.get_pending_buy_quantity(
            security_id, exclude_order_id=exclude_order_id
        )

    def _get_pending_sell_quantity(self, security_id: UUID,
                                  exclude_order_id: Optional[UUID] = None) -> Decimal:
        """Reserve shares committed to other active sell orders.

        Without this reservation, two individually valid sell orders could
        collectively exceed the owned position before either one fills.
        """
        manager = getattr(self, "order_manager", None)
        if manager is None:
            return Decimal('0')
        return sum(
            (
                order.remaining_quantity
                for order in manager.get_active_orders(security_id)
                if order.order_id != exclude_order_id
                and order.side == OrderSide.SELL
                and order.is_active
            ),
            Decimal('0'),
        )

    def _estimate_nav(self, current_price: Decimal,
                     security_id: Optional[UUID] = None,
                     security_prices: Optional[Dict[UUID, Decimal]] = None,
                     as_of: Optional[date] = None) -> Decimal:
        """Return fully marked NAV; missing marks fail closed.

        Never apply the candidate's quote to unrelated holdings. If any
        existing position lacks a current mark, NAV is invalid for new risk.
        """
        prices = dict(security_prices or {})
        # Risk authorization is evaluated against the current decision book.
        # Supply its explicit lot-derived quantity snapshot; the generic NAV
        # calculator must never infer historical quantities from mutable lots.
        position_quantities: Dict[UUID, Decimal] = {}
        for lot in self.tax_lots._lots.values():
            if lot.remaining_quantity > 0:
                position_quantities[lot.security_id] = (
                    position_quantities.get(lot.security_id, Decimal("0"))
                    + lot.remaining_quantity
                )
        try:
            snapshot = self.nav_calc.calculate_nav(
                as_of or date.today(),
                prices,
                allow_incomplete=False,
                position_quantities=position_quantities,
            )
        except Exception as exc:
            logger.error("Risk NAV unavailable; rejecting new risk: %s", exc)
            return Decimal('0')
        return snapshot.nav if snapshot.nav > 0 else Decimal('0')
    
    def _get_limit(self, limit_type: LimitType) -> Optional[RiskLimit]:
        now = datetime.utcnow()
        for limit in self._limits.values():
            if limit.limit_type == limit_type and limit.is_active_at(now):
                return limit
        return None
    
    def _calculate_reduced_quantity(self, original: Decimal,
                                   failures: List[CheckResult]) -> Decimal:
        # Prefer exact whole-share capacity computed from position and pending
        # exposure. The legacy proportional fallback is retained for other
        # soft checks that do not yet expose a quantity recommendation.
        recommended = [
            result.max_approved_quantity
            for result in failures
            if result.max_approved_quantity is not None
        ]
        if recommended:
            return max(Decimal('0'), min([original, *recommended]).quantize(Decimal('1')))
        max_reduction_ratio = Decimal('1')
        for result in failures:
            if result.threshold > 0 and result.current_value > 0:
                ratio = result.threshold / result.current_value
                max_reduction_ratio = min(max_reduction_ratio, ratio)
        reduced = original * max_reduction_ratio
        return max(Decimal('0'), reduced.quantize(Decimal('1')))
    
    def _create_approval(self, order_state: OrderState,
                        approved_qty: Decimal, reason: str,
                        checks: List[CheckResult]) -> RiskAuthorization:
        event = RiskEvent(
            event_id=uuid4(),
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
        event = RiskEvent(
            event_id=uuid4(),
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
        event_type = (
            RiskEventType.LIMIT_BREACH_SOFT if modified
            else RiskEventType.LIMIT_BREACH_HARD
        )
        for result in failures:
            event = RiskEvent(
                event_id=uuid4(),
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
        for result in warnings:
            event = RiskEvent(
                event_id=uuid4(),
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
        event = RiskEvent(
            event_id=uuid4(),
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
        return self._is_halted
    
    @property
    def halt_reason(self) -> str:
        return self._halt_reason
    
    @property
    def current_drawdown(self) -> Decimal:
        return self._current_drawdown
    
    def get_active_limits(self) -> List[RiskLimit]:
        now = datetime.utcnow()
        return [l for l in self._limits.values() if l.is_active_at(now)]
    
    def get_event_statistics(self) -> Dict:
        return self.event_logger.get_statistics()
