"""Paper broker with realistic fill simulation."""

from datetime import date, datetime
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Dict, Optional, List, Tuple
from uuid import UUID
from dataclasses import dataclass
import random
import logging

from quant_next.execution.events import OrderSide, OrderType, OrderStatus
from quant_next.execution.simulator import ExecutionSimulator, SimulatorConfig
from quant_next.accounting.fee_schedule import (
    FeeSchedule, FeeScheduleError, FeeScheduleGrade, FeeSide,
)
from quant_next.paper.market_restrictions import (
    MarketExecutionRestrictions, restriction_rejection_reason,
)

logger = logging.getLogger(__name__)


@dataclass
class PaperBrokerConfig:
    """Configuration for paper broker simulation.
    
    All parameters should be calibrated from real execution data
    before using for research validation.
    """
    # Spread model
    base_spread_bps: Decimal = Decimal('10')      # 10 bps base spread
    spread_vol_multiplier: Decimal = Decimal('2')  # Spread widens with vol
    
    # Slippage model
    base_slippage_bps: Decimal = Decimal('5')     # 5 bps base slippage
    slippage_uncertainty_bps: Decimal = Decimal('3')  # Random component
    
    # Impact model
    impact_coefficient: Decimal = Decimal('0.1')
    impact_exponent: Decimal = Decimal('0.5')     # Square-root impact
    
    # Fill probability
    limit_fill_probability: Decimal = Decimal('0.85')
    market_fill_probability: Decimal = Decimal('0.99')
    
    # Partial fills
    partial_fill_probability: Decimal = Decimal('0.15')
    min_partial_fill_ratio: Decimal = Decimal('0.3')
    
    # Circuit breaker
    circuit_lock_probability: Decimal = Decimal('0.01')
    
    # Fees
    brokerage_rate: Decimal = Decimal('0.0003')   # 3 bps
    min_brokerage: Decimal = Decimal('20')        # Legacy estimate only
    
    # An explicit effective-dated fee schedule is required for production-grade
    # paper evidence. No statutory rates are bundled or assumed here.
    fee_schedule: Optional[FeeSchedule] = None
    product_type: str = "cash_delivery"
    require_reconciled_fee_schedule: bool = False
    minimum_fee_schedule_grade: FeeScheduleGrade = FeeScheduleGrade.UNVERIFIED
    
    # Random seed for reproducibility
    random_seed: Optional[int] = 0

    # Optional hard participation cap. Production-style paper runs can require
    # an explicit, operator-approved value; no universal ADV percentage is
    # fabricated as a default.
    max_participation_rate: Optional[Decimal] = None
    require_participation_limit: bool = False
    require_market_restrictions: bool = False

    def __post_init__(self) -> None:
        probabilities = (
            ("limit_fill_probability", self.limit_fill_probability),
            ("market_fill_probability", self.market_fill_probability),
            ("partial_fill_probability", self.partial_fill_probability),
            ("circuit_lock_probability", self.circuit_lock_probability),
        )
        for name, value in probabilities:
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
            if not Decimal("0") <= value <= Decimal("1"):
                raise ValueError(f"{name} must be in [0, 1]")

        non_negative = (
            ("base_spread_bps", self.base_spread_bps),
            ("spread_vol_multiplier", self.spread_vol_multiplier),
            ("base_slippage_bps", self.base_slippage_bps),
            ("slippage_uncertainty_bps", self.slippage_uncertainty_bps),
            ("impact_coefficient", self.impact_coefficient),
            ("impact_exponent", self.impact_exponent),
            ("brokerage_rate", self.brokerage_rate),
            ("min_brokerage", self.min_brokerage),
        )
        for name, value in non_negative:
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be a finite non-negative Decimal")

        if (
            not isinstance(self.min_partial_fill_ratio, Decimal)
            or not self.min_partial_fill_ratio.is_finite()
            or not Decimal("0") < self.min_partial_fill_ratio <= Decimal("1")
        ):
            raise ValueError("min_partial_fill_ratio must be in (0, 1]")
        if self.max_participation_rate is not None:
            if (
                not isinstance(self.max_participation_rate, Decimal)
                or not self.max_participation_rate.is_finite()
                or not Decimal("0") < self.max_participation_rate <= Decimal("1")
            ):
                raise ValueError("max_participation_rate must be in (0, 1]")
        if not isinstance(self.require_participation_limit, bool):
            raise TypeError("require_participation_limit must be a boolean")
        if not isinstance(self.require_market_restrictions, bool):
            raise TypeError("require_market_restrictions must be a boolean")
        if self.require_participation_limit and self.max_participation_rate is None:
            raise ValueError("required participation limit must be explicitly configured")
        if not isinstance(self.require_reconciled_fee_schedule, bool):
            raise TypeError("require_reconciled_fee_schedule must be a boolean")
        if not isinstance(self.product_type, str) or not self.product_type.strip():
            raise ValueError("product_type must be a non-empty string")
        if self.random_seed is not None and (
            isinstance(self.random_seed, bool) or not isinstance(self.random_seed, int)
        ):
            raise TypeError("random_seed must be an integer or None")


class PaperBroker:
    """Paper broker simulating realistic execution.
    
    Models:
    - Bid-ask spread
    - Market impact
    - Slippage
    - Partial fills
    - Circuit locks
    - Brokerage fees
    
    Does NOT assume every order fills at displayed price.
    All parameters should be calibrated from real data.
    """
    
    def __init__(self, config: Optional[PaperBrokerConfig] = None):
        self.config = config or PaperBrokerConfig()
        
        # Per-instance RNG for reproducibility (avoids shared global state)
        self._rng = random.Random(self.config.random_seed)
        
        # Track simulated fills
        self._fill_history: List[Dict] = []
        self._circuit_locked: Dict[UUID, bool] = {}
        
        logger.info("PaperBroker initialized")
    
    def set_circuit_lock(self, security_id: UUID, locked: bool) -> None:
        """Set circuit lock status for a security."""
        self._circuit_locked[security_id] = locked
    
    def simulate_fill(self, security_id: UUID, side: OrderSide,
                     order_type: OrderType, quantity: Decimal,
                     limit_price: Optional[Decimal],
                     reference_price: Decimal,
                     daily_volume: int,
                     volatility: Decimal,
                     trade_date: Optional[date] = None,
                     exchange: Optional[str] = None,
                     tick_size: Optional[Decimal] = None,
                     market_restrictions: Optional[MarketExecutionRestrictions] = None,
                     reference_price_is_executable_quote: bool = False) -> Dict:
        """Simulate order fill.
        
        Args:
            security_id: Security being traded
            side: Buy or sell
            order_type: Market or limit
            quantity: Order quantity
            limit_price: Limit price (None for market orders)
            reference_price: Current/reference market price
            daily_volume: Daily trading volume
            volatility: Recent volatility (for spread/impact scaling)
            
        Returns:
            Fill result dictionary with keys:
            - filled: bool
            - fill_quantity: Decimal
            - fill_price: Decimal
            - fees: Decimal
            - reason: str (if not filled)
        """
        # Validate the complete execution input before consuming RNG or
        # changing fill history. Missing volume is never replaced with a
        # synthetic impact assumption.
        if not isinstance(security_id, UUID):
            raise TypeError("security_id must be a UUID")
        if not isinstance(side, OrderSide) or not isinstance(order_type, OrderType):
            raise TypeError("side and order_type must be execution enums")
        if not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity <= 0:
            return self._no_fill("Order quantity must be a positive finite Decimal")
        if not isinstance(reference_price, Decimal) or not reference_price.is_finite() or reference_price <= 0:
            return self._no_fill("Reference price must be a positive finite Decimal")
        if isinstance(daily_volume, bool) or not isinstance(daily_volume, int) or daily_volume <= 0:
            return self._no_fill("Positive integer daily volume is required")
        if not isinstance(volatility, Decimal) or not volatility.is_finite() or volatility < 0:
            return self._no_fill("Volatility must be a finite non-negative Decimal")
        if trade_date is not None and type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date or None")
        if tick_size is not None and (
            not isinstance(tick_size, Decimal) or not tick_size.is_finite() or tick_size <= 0
        ):
            return self._no_fill("Instrument tick size must be a positive finite Decimal")
        if not isinstance(reference_price_is_executable_quote, bool):
            raise TypeError("reference_price_is_executable_quote must be a boolean")
        if exchange is not None and (
            not isinstance(exchange, str) or not exchange.strip()
        ):
            raise ValueError("exchange must be a non-empty string or None")
        if order_type == OrderType.LIMIT and (
            not isinstance(limit_price, Decimal)
            or not limit_price.is_finite()
            or limit_price <= 0
        ):
            return self._no_fill("Limit order missing a valid positive finite limit price")

        restriction_reason = restriction_rejection_reason(
            market_restrictions,
            trade_date=trade_date,
            side=side,
            reference_price=reference_price,
            required=self.config.require_market_restrictions,
        )
        if restriction_reason is not None:
            return self._no_fill(restriction_reason)

        if self.config.require_participation_limit and self.config.max_participation_rate is None:
            return self._no_fill("Explicit maximum participation rate is required")
        eligible_quantity = quantity
        if self.config.max_participation_rate is not None:
            participation_capacity = (
                Decimal(daily_volume) * self.config.max_participation_rate
            ).to_integral_value(rounding=ROUND_DOWN)
            eligible_quantity = min(quantity, participation_capacity)
            if eligible_quantity <= 0:
                return self._no_fill("Daily volume is insufficient for the configured participation limit")

        # Check circuit lock
        if self._circuit_locked.get(security_id, False):
            if side == OrderSide.BUY:
                return self._no_fill("Upper circuit lock")
            else:
                return self._no_fill("Lower circuit lock")
        
        # Determine fill probability
        if order_type == OrderType.MARKET:
            fill_prob = float(self.config.market_fill_probability)
        else:
            fill_prob = float(self.config.limit_fill_probability)
            
            # Adjust for limit price vs market
            if limit_price:
                if side == OrderSide.BUY and limit_price < reference_price:
                    price_diff = (reference_price - limit_price) / reference_price
                    fill_prob *= max(0.1, 1 - float(price_diff) * 10)
                elif side == OrderSide.SELL and limit_price > reference_price:
                    price_diff = (limit_price - reference_price) / reference_price
                    fill_prob *= max(0.1, 1 - float(price_diff) * 10)
        
        # Roll for fill
        if self._rng.random() > fill_prob:
            return self._no_fill("No fill (probability)")
        
        # Calculate fill quantity (possibly partial)
        fill_quantity = eligible_quantity
        if self._rng.random() < float(self.config.partial_fill_probability):
            min_ratio = float(self.config.min_partial_fill_ratio)
            ratio = self._rng.uniform(min_ratio, 1.0)
            fill_quantity = (eligible_quantity * Decimal(str(ratio))).quantize(Decimal('1'))
        if fill_quantity <= 0:
            return self._no_fill("Participation/partial-fill quantity is below one tradable share")

        # Calculate fill price
        fill_price = self._calculate_fill_price(
            side, order_type, limit_price, reference_price,
            fill_quantity, daily_volume, volatility, tick_size=tick_size,
            reference_price_is_executable_quote=reference_price_is_executable_quote,
        )
        
        # A limit order must never execute through its price cap. Compare the
        # modeled executable price (spread + impact + slippage included) with
        # the submitted limit; otherwise retain the order as unfilled.
        if order_type == OrderType.LIMIT and limit_price is not None:
            if side == OrderSide.BUY and fill_price > limit_price:
                return self._no_fill("Buy limit not marketable after execution costs")
            if side == OrderSide.SELL and fill_price < limit_price:
                return self._no_fill("Sell limit not marketable after execution costs")
        restriction_reason = restriction_rejection_reason(
            market_restrictions,
            trade_date=trade_date,
            side=side,
            reference_price=reference_price,
            modeled_fill_price=fill_price,
            required=self.config.require_market_restrictions,
        )
        if restriction_reason is not None:
            return self._no_fill(restriction_reason)

        # Calculate fees from a caller-supplied, effective-dated schedule when
        # present. In required mode, missing/unreconciled schedules fail closed.
        fee_metadata: Dict[str, object]
        configured_schedule = self.config.fee_schedule
        if configured_schedule is not None:
            if not exchange or not exchange.strip():
                return self._no_fill("Instrument exchange is required for configured fee schedule")
            if configured_schedule.exchange.strip().upper() != exchange.strip().upper():
                return self._no_fill(
                    f"Fee schedule exchange {configured_schedule.exchange} does not match instrument exchange {exchange}"
                )
            if configured_schedule.product_type != self.config.product_type:
                return self._no_fill(
                    f"Fee schedule product {configured_schedule.product_type} does not match configured product {self.config.product_type}"
                )
        if self.config.require_reconciled_fee_schedule:
            if configured_schedule is None:
                return self._no_fill("Broker-reconciled fee schedule is required")
            if trade_date is None:
                return self._no_fill("Trade date is required for effective-dated charges")
            if configured_schedule.grade.rank < FeeScheduleGrade.BROKER_RECONCILED.rank:
                return self._no_fill("Fee schedule is not broker-reconciled")
        if configured_schedule is not None:
            if trade_date is None:
                return self._no_fill("Trade date is required for configured fee schedule")
            try:
                breakdown = configured_schedule.calculate(
                    side=FeeSide.BUY if side is OrderSide.BUY else FeeSide.SELL,
                    trade_date=trade_date,
                    quantity=fill_quantity,
                    price=fill_price,
                    minimum_grade=self.config.minimum_fee_schedule_grade,
                )
            except FeeScheduleError as exc:
                return self._no_fill(f"Fee schedule rejected fill: {exc}")
            fees = breakdown.total
            fee_metadata = {
                "fee_model": "effective_dated_schedule",
                "fee_breakdown": breakdown.as_metadata(),
            }
        else:
            fees = self._calculate_fees(fill_quantity, fill_price)
            fee_metadata = {
                "fee_model": "legacy_simplified_estimate",
                "fee_breakdown": {
                    "schedule_id": "legacy-simplified-estimate",
                    "schedule_grade": "unverified",
                    "exchange": "unknown",
                    "side": side.value,
                    "trade_date": trade_date.isoformat() if trade_date else None,
                    "quantity": str(fill_quantity),
                    "price": str(fill_price),
                    "total": str(fees),
                    "lines": [{
                        "code": "legacy_estimate",
                        "amount": str(fees),
                        "source_ref": "paper-broker-config-approximation",
                        "basis": "aggregate_estimate",
                        "effective_from": None,
                    }],
                },
            }

        result = {
            'filled': True,
            'fill_quantity': fill_quantity,
            'fill_price': fill_price,
            'fees': fees,
            **fee_metadata,
            'is_partial': fill_quantity < quantity,
            'slippage': abs(fill_price - reference_price),
            'reference_price': reference_price,
            'reference_price_is_executable_quote': reference_price_is_executable_quote,
            'tick_size_used': str(tick_size or Decimal("0.05")),
            'tick_size_source': "quote" if tick_size is not None else "legacy_default_unverified",
            'market_restriction_ref': market_restrictions.source_ref if market_restrictions else None,
            'market_restriction_sha256': market_restrictions.source_sha256 if market_restrictions else None,
            'market_restriction_public_available_at': market_restrictions.public_available_at.isoformat() if market_restrictions else None,
            'market_restriction_system_ingested_at': market_restrictions.system_ingested_at.isoformat() if market_restrictions else None,
        }
        
        self._fill_history.append(result)
        
        logger.debug(
            f"Simulated fill: {side.value} {fill_quantity}/{quantity} @ "
            f"{fill_price} (ref={reference_price})"
        )
        
        return result
    
    def _calculate_fill_price(self, side: OrderSide, order_type: OrderType,
                             limit_price: Optional[Decimal],
                             reference_price: Decimal,
                             quantity: Decimal, daily_volume: int,
                             volatility: Decimal,
                             tick_size: Optional[Decimal] = None,
                             reference_price_is_executable_quote: bool = False) -> Decimal:
        """Calculate realistic fill price using pure Decimal arithmetic."""
        # Execution cost is formed from the current reference market, not from
        # the trader's limit. The limit is a constraint checked by simulate_fill.
        base_price = reference_price
        
        # Spread component — pure Decimal
        vol_factor = Decimal('1') + volatility * self.config.spread_vol_multiplier
        spread_bps = self.config.base_spread_bps * vol_factor
        spread = (
            Decimal('0') if reference_price_is_executable_quote
            else base_price * spread_bps / Decimal('10000')
        )
        
        # Impact component
        participation = quantity / Decimal(str(daily_volume))
        part_float = float(participation)
        exp_float = float(self.config.impact_exponent)
        impact_factor = Decimal(str(part_float ** exp_float))
        impact = base_price * self.config.impact_coefficient * impact_factor
        
        # Slippage (random)
        slippage_bps = self._rng.gauss(
            float(self.config.base_slippage_bps),
            float(self.config.slippage_uncertainty_bps)
        )
        slippage = base_price * Decimal(str(abs(slippage_bps))) / Decimal('10000')
        
        if side == OrderSide.BUY:
            fill_price = base_price + spread / 2 + impact + slippage
        else:
            fill_price = base_price - spread / 2 - impact - slippage
        
        effective_tick = tick_size or Decimal("0.05")
        rounding = ROUND_DOWN if side == OrderSide.SELL else ROUND_UP
        units = (fill_price / effective_tick).to_integral_value(rounding=rounding)
        return max(effective_tick, units * effective_tick)
    
    def _calculate_fees(self, quantity: Decimal, price: Decimal) -> Decimal:
        """Calculate transaction fees."""
        notional = quantity * price
        
        # Brokerage
        brokerage = max(
            notional * self.config.brokerage_rate,
            self.config.min_brokerage
        )
        
        # STT (simplified - 0.1% for delivery)
        stt = notional * Decimal('0.001')
        
        # Other charges (exchange, SEBI, stamp duty) - simplified
        other = notional * Decimal('0.0005')
        
        total = brokerage + stt + other
        return total.quantize(Decimal('0.01'))
    
    def _no_fill(self, reason: str) -> Dict:
        """Return no-fill result."""
        return {
            'filled': False,
            'fill_quantity': Decimal('0'),
            'fill_price': Decimal('0'),
            'fees': Decimal('0'),
            'reason': reason
        }
    
    def get_fill_statistics(self) -> Dict:
        """Get statistics on simulated fills."""
        if not self._fill_history:
            return {'total_fills': 0}
        
        filled = [f for f in self._fill_history if f['filled']]
        partial = [f for f in filled if f.get('is_partial', False)]
        
        slippages = [float(f['slippage']) for f in filled]
        
        return {
            'total_attempts': len(self._fill_history),
            'total_fills': len(filled),
            'fill_rate': len(filled) / len(self._fill_history),
            'partial_fills': len(partial),
            'partial_fill_rate': len(partial) / len(filled) if filled else 0,
            'avg_slippage': sum(slippages) / len(slippages) if slippages else 0,
            'max_slippage': max(slippages) if slippages else 0
        }
