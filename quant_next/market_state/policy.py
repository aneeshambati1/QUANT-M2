"""Conservative translation of continuous market-state axes into risk policy.

This module does not create hard limits or authorize orders. It only makes the
scenario optimizer more conservative when supplied, point-in-time axes indicate
stress or uncertainty. Independent RiskAuthority limits remain binding.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from quant_next.market_state.axes import MarketStateAxes

_ZERO = Decimal("0")
_ONE = Decimal("1")


@dataclass(frozen=True)
class MarketStatePolicyAdjustment:
    stress_score: Decimal
    uncertainty_score: Decimal
    risk_aversion_multiplier: Decimal
    cash_reserve_addon: Decimal
    notes: tuple[str, ...]

    def __post_init__(self) -> None:
        for name, value in (
            ("stress_score", self.stress_score),
            ("uncertainty_score", self.uncertainty_score),
            ("risk_aversion_multiplier", self.risk_aversion_multiplier),
            ("cash_reserve_addon", self.cash_reserve_addon),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if not _ZERO <= self.stress_score <= _ONE:
            raise ValueError("stress_score must be in [0, 1]")
        if not _ZERO <= self.uncertainty_score <= _ONE:
            raise ValueError("uncertainty_score must be in [0, 1]")
        if not Decimal("1") <= self.risk_aversion_multiplier <= Decimal("2"):
            raise ValueError("risk_aversion_multiplier must be in [1, 2]")
        if not _ZERO <= self.cash_reserve_addon <= Decimal("0.05"):
            raise ValueError("cash_reserve_addon must be in [0, 0.05]")
        if not isinstance(self.notes, tuple) or any(
            not isinstance(item, str) or not item.strip() for item in self.notes
        ):
            raise ValueError("notes must be a tuple of non-empty strings")


def compute_market_state_policy_adjustment(
    axes: MarketStateAxes,
) -> MarketStatePolicyAdjustment:
    """Map normalized stress axes to a bounded optimizer risk adjustment.

    High volatility, weak trend breadth, liquidity/surveillance stress and
    dispersion receive weights 0.40/0.25/0.25/0.10. Missing values are not
    treated as healthy: they receive conservative stress priors and the axis'
    uncertainty is included separately. The mapping is a transparent policy
    heuristic, not an empirically fitted risk model.
    """
    if not isinstance(axes, MarketStateAxes):
        raise TypeError("axes must be MarketStateAxes")

    weighted = (
        ("vol_stress", axes.vol_stress, Decimal("0.40"), Decimal("0.75")),
        ("trend_breadth", axes.trend_breadth, Decimal("0.25"), Decimal("0.50")),
        ("liquidity_surveillance", axes.liquidity_surveillance, Decimal("0.25"), Decimal("0.75")),
        ("dispersion_corr", axes.dispersion_corr, Decimal("0.10"), Decimal("0.50")),
    )
    stress = _ZERO
    uncertainty = _ZERO
    notes = []
    for name, estimate, weight, missing_prior in weighted:
        value = estimate.value
        if value is None:
            component_stress = missing_prior
            notes.append(f"{name}:missing_conservative_prior")
        else:
            component_stress = _ONE - value if name == "trend_breadth" else value
        stress += weight * component_stress
        uncertainty += weight * estimate.uncertainty
        if estimate.quality_flags:
            notes.append(f"{name}:quality_flags_present")

    stress = min(_ONE, max(_ZERO, stress))
    uncertainty = min(_ONE, max(_ZERO, uncertainty))
    adjusted_stress = min(_ONE, stress + Decimal("0.15") * uncertainty)
    multiplier = _ONE + adjusted_stress
    reserve_addon = min(Decimal("0.05"), Decimal("0.05") * adjusted_stress)
    return MarketStatePolicyAdjustment(
        stress_score=stress,
        uncertainty_score=uncertainty,
        risk_aversion_multiplier=multiplier,
        cash_reserve_addon=reserve_addon,
        notes=tuple(notes),
    )


__all__ = [
    "MarketStatePolicyAdjustment",
    "compute_market_state_policy_adjustment",
]
