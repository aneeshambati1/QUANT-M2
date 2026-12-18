"""Shared deterministic execution-cost and participation model.

The optimizer uses deterministic estimates from this module. The paper broker
uses the same spread/impact equations but may inject a seeded stochastic
slippage draw when simulating an individual fill.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Optional

_ZERO = Decimal("0")
_ONE = Decimal("1")
_BPS = Decimal("10000")


def _finite_non_negative(name: str, value: Decimal) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value < _ZERO:
        raise ValueError(f"{name} must be a finite non-negative Decimal")


@dataclass(frozen=True)
class ExecutionCostEstimate:
    """Deterministic one-way execution-cost estimate for a proposed order."""

    quantity: Decimal
    reference_price: Decimal
    notional: Decimal
    participation_rate: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    impact_cost: Decimal

    @property
    def total_cost(self) -> Decimal:
        return self.spread_cost + self.slippage_cost + self.impact_cost

    @property
    def cost_rate(self) -> Decimal:
        return self.total_cost / self.notional if self.notional > _ZERO else _ZERO


@dataclass(frozen=True)
class ExecutionCostModel:
    """Shared equations for deterministic sizing and stochastic paper fills.

    impact_coefficient is a fractional price-impact coefficient:
        impact_fraction = coefficient * participation ** exponent

    A volume measure is used exactly as supplied. Callers must distinguish
    session volume from ADV; this class never relabels one as the other.
    """

    base_spread_bps: Decimal = Decimal("10")
    spread_vol_multiplier: Decimal = Decimal("2")
    base_slippage_bps: Decimal = Decimal("5")
    impact_coefficient: Decimal = Decimal("0.1")
    impact_exponent: Decimal = Decimal("0.5")
    max_participation_rate: Optional[Decimal] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("base_spread_bps", self.base_spread_bps),
            ("spread_vol_multiplier", self.spread_vol_multiplier),
            ("base_slippage_bps", self.base_slippage_bps),
            ("impact_coefficient", self.impact_coefficient),
        ):
            _finite_non_negative(name, value)
        if (
            not isinstance(self.impact_exponent, Decimal)
            or not self.impact_exponent.is_finite()
            or self.impact_exponent < _ZERO
        ):
            raise ValueError("impact_exponent must be a finite non-negative Decimal")
        if self.max_participation_rate is not None:
            if (
                not isinstance(self.max_participation_rate, Decimal)
                or not self.max_participation_rate.is_finite()
                or not _ZERO < self.max_participation_rate <= _ONE
            ):
                raise ValueError("max_participation_rate must be a finite Decimal in (0, 1]")

    @staticmethod
    def _volume(value: int | Decimal) -> Decimal:
        if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
            raise TypeError("volume must be a positive integer or Decimal")
        volume = Decimal(value) if isinstance(value, int) else value
        if not volume.is_finite() or volume <= _ZERO:
            raise ValueError("volume must be a positive finite value")
        return volume

    def spread_bps(self, volatility: Decimal) -> Decimal:
        _finite_non_negative("volatility", volatility)
        return self.base_spread_bps * (_ONE + volatility * self.spread_vol_multiplier)

    def participation_rate(self, quantity: Decimal, volume: int | Decimal) -> Decimal:
        _finite_non_negative("quantity", quantity)
        if quantity <= _ZERO:
            raise ValueError("quantity must be positive")
        return quantity / self._volume(volume)

    def max_order_quantity(self, volume: int | Decimal) -> Optional[Decimal]:
        """Return whole-share capacity, or None when no cap is configured."""
        available_volume = self._volume(volume)
        if self.max_participation_rate is None:
            return None
        return (available_volume * self.max_participation_rate).to_integral_value(
            rounding=ROUND_DOWN
        )

    def impact_fraction(self, quantity: Decimal, volume: int | Decimal) -> Decimal:
        participation = self.participation_rate(quantity, volume)
        return self.impact_coefficient * (participation ** self.impact_exponent)

    def impact_per_share(
        self, reference_price: Decimal, quantity: Decimal, volume: int | Decimal
    ) -> Decimal:
        _finite_non_negative("reference_price", reference_price)
        if reference_price <= _ZERO:
            raise ValueError("reference_price must be positive")
        return reference_price * self.impact_fraction(quantity, volume)

    def estimate_cost(
        self,
        *,
        quantity: Decimal,
        reference_price: Decimal,
        volume: int | Decimal,
        volatility: Decimal,
        observed_spread_bps: Optional[Decimal] = None,
    ) -> ExecutionCostEstimate:
        """Estimate half-spread, base slippage and impact deterministically."""
        if not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity <= _ZERO:
            raise ValueError("quantity must be a positive finite Decimal")
        if (
            not isinstance(reference_price, Decimal)
            or not reference_price.is_finite()
            or reference_price <= _ZERO
        ):
            raise ValueError("reference_price must be a positive finite Decimal")
        _finite_non_negative("volatility", volatility)
        spread_bps = (
            self.spread_bps(volatility)
            if observed_spread_bps is None else observed_spread_bps
        )
        _finite_non_negative("observed_spread_bps", spread_bps)
        volume_value = self._volume(volume)
        notional = quantity * reference_price
        spread_cost = notional * spread_bps / Decimal("20000")
        slippage_cost = notional * self.base_slippage_bps / _BPS
        participation = quantity / volume_value
        impact_cost = notional * self.impact_coefficient * (
            participation ** self.impact_exponent
        )
        return ExecutionCostEstimate(
            quantity=quantity,
            reference_price=reference_price,
            notional=notional,
            participation_rate=participation,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            impact_cost=impact_cost,
        )

    def execution_price(
        self,
        *,
        side: str,
        reference_price: Decimal,
        quantity: Decimal,
        daily_volume: int,
        volatility: Decimal,
        slippage_bps: Optional[Decimal] = None,
        executable_quote: bool = False,
        tick_size: Optional[Decimal] = None,
    ) -> Decimal:
        """Return a side-adjusted price with shared spread/impact equations."""
        side_key = side.strip().lower() if isinstance(side, str) else ""
        if side_key not in {"buy", "sell"}:
            raise ValueError("side must be 'buy' or 'sell'")
        if (
            not isinstance(reference_price, Decimal)
            or not reference_price.is_finite()
            or reference_price <= _ZERO
        ):
            raise ValueError("reference_price must be a positive finite Decimal")
        if not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity <= _ZERO:
            raise ValueError("quantity must be a positive finite Decimal")
        if isinstance(daily_volume, bool) or not isinstance(daily_volume, int) or daily_volume <= 0:
            raise ValueError("daily_volume must be a positive integer")
        _finite_non_negative("volatility", volatility)
        selected_slippage = self.base_slippage_bps if slippage_bps is None else slippage_bps
        _finite_non_negative("slippage_bps", selected_slippage)
        if not isinstance(executable_quote, bool):
            raise TypeError("executable_quote must be a boolean")
        spread = (
            _ZERO if executable_quote
            else reference_price * self.spread_bps(volatility) / _BPS
        )
        impact = self.impact_per_share(reference_price, quantity, daily_volume)
        slippage = reference_price * selected_slippage / _BPS
        if side_key == "buy":
            result = reference_price + spread / Decimal("2") + impact + slippage
        else:
            result = reference_price - spread / Decimal("2") - impact - slippage
        effective_tick = Decimal("0.05") if tick_size is None else tick_size
        if (
            not isinstance(effective_tick, Decimal)
            or not effective_tick.is_finite()
            or effective_tick <= _ZERO
        ):
            raise ValueError("tick_size must be a positive finite Decimal")
        rounding = ROUND_UP if side_key == "buy" else ROUND_DOWN
        units = (result / effective_tick).to_integral_value(rounding=rounding)
        return max(effective_tick, units * effective_tick)


__all__ = ["ExecutionCostEstimate", "ExecutionCostModel"]
