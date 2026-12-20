"""Lightweight signal-based portfolio allocator (research benchmark).

Allocates capital across competing discovery signals using:
- Signal strength tier weighting
- Market-state-aware cash reserve
- Basic correlation filtering via sector diversification
- Liquidity-aware position sizing

This is NOT the full joint optimizer. It does not perform marginal
contribution analysis or CVaR optimization. Those belong in Phase 4.
The Risk Kernel retains absolute veto power over every order.
"""

from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass, field
import logging

from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AllocationDecision:
    """One allocation decision for one signal."""
    signal_id: UUID
    security_id: UUID
    symbol: str
    family_name: str
    target_weight: Decimal
    target_quantity: int
    action: str
    reason: str
    estimated_cost_bps: Decimal


class SignalAllocator:
    """Research-benchmark allocator with market-state awareness."""

    BASE_POSITION_WEIGHT = Decimal("0.05")
    MAX_POSITION_WEIGHT = Decimal("0.05")
    STRONG_MULTIPLIER = Decimal("2.0")
    MAX_POSITIONS = 15
    MAX_SECTOR_WEIGHT = Decimal("0.25")
    MIN_CASH_RESERVE = Decimal("0.05")
    HIGH_VOL_CASH_RESERVE = Decimal("0.20")
    TRANSITIONAL_CASH_RESERVE = Decimal("0.10")

    def __init__(self, nav: Decimal, available_cash: Decimal,
                 existing_positions: Dict[UUID, Dict],
                 sector_map: Optional[Dict[str, str]] = None):
        for name, value in (("nav", nav), ("available_cash", available_cash)):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if nav <= 0 or available_cash < 0:
            raise ValueError("nav must be positive and available_cash cannot be negative")
        if not isinstance(existing_positions, dict):
            raise TypeError("existing_positions must be a dictionary")
        if sector_map is not None and not isinstance(sector_map, dict):
            raise TypeError("sector_map must be a dictionary or None")
        self.nav = nav
        self.available_cash = available_cash
        self.existing_positions = existing_positions
        self.sector_map = sector_map or {}

    def allocate(self, signals: List[DiscoverySignal],
                 market_state: Optional[AggregateMarketState] = None,
                 prices: Optional[Dict[str, Decimal]] = None,
                 ) -> List[AllocationDecision]:
        if not signals:
            return []

        prices = prices or {}
        cash_reserve = self._compute_cash_reserve(market_state)
        # Existing cash is a hard funding ceiling; the regime reserve is a
        # separate portfolio policy ceiling. Neither may be bypassed by a
        # strong-signal multiplier.
        deployable = min(
            self.available_cash / self.nav,
            Decimal("1") - cash_reserve,
        )

        ranked = sorted(signals, key=lambda s: (
            0 if s.signal_strength == SignalStrength.STRONG else 1,
            -(s.confidence_score or 0.0),
        ))

        decisions: List[AllocationDecision] = []
        allocated_weight = Decimal("0")
        sector_weights: Dict[str, Decimal] = {}
        n_positions = len(self.existing_positions)

        for sig in ranked:
            sym = sig.causal_entity_id
            price = prices.get(sym, Decimal("0"))

            if price <= 0:
                decisions.append(AllocationDecision(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", reason="No price available",
                    estimated_cost_bps=Decimal("0"),
                ))
                continue

            if n_positions >= self.MAX_POSITIONS:
                decisions.append(AllocationDecision(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", reason=f"Max positions ({self.MAX_POSITIONS}) reached",
                    estimated_cost_bps=Decimal("0"),
                ))
                continue

            multiplier = self.STRONG_MULTIPLIER if sig.signal_strength == SignalStrength.STRONG else Decimal("1")
            weight = min(
                self.BASE_POSITION_WEIGHT * multiplier,
                self.MAX_POSITION_WEIGHT,
            )

            sector = self.sector_map.get(sym, "UNKNOWN")
            current_sector_w = sector_weights.get(sector, Decimal("0"))
            if current_sector_w + weight > self.MAX_SECTOR_WEIGHT:
                weight = max(Decimal("0"), self.MAX_SECTOR_WEIGHT - current_sector_w)

            remaining = deployable - allocated_weight
            if weight > remaining:
                weight = max(Decimal("0"), remaining)

            if weight <= 0:
                decisions.append(AllocationDecision(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", reason="Insufficient deployable capital",
                    estimated_cost_bps=Decimal("0"),
                ))
                continue

            notional = self.nav * weight
            qty = int(notional / price)
            if qty <= 0:
                decisions.append(AllocationDecision(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", reason="Quantity rounds to zero",
                    estimated_cost_bps=Decimal("0"),
                ))
                continue

            cost_bps = Decimal("20")

            decisions.append(AllocationDecision(
                signal_id=sig.signal_id, security_id=sig.security_id,
                symbol=sym, family_name=sig.family_name,
                target_weight=weight, target_quantity=qty,
                action="BUY", reason=f"{sig.signal_strength.value} signal, {sig.family_name}",
                estimated_cost_bps=cost_bps,
            ))

            allocated_weight += weight
            sector_weights[sector] = current_sector_w + weight
            n_positions += 1

        logger.info(
            "Allocator: %d signals → %d BUY decisions, %.1f%% deployed, %.1f%% cash reserve",
            len(signals), sum(1 for d in decisions if d.action == "BUY"),
            float(allocated_weight * 100), float(cash_reserve * 100),
        )
        return decisions

    def _compute_cash_reserve(self, market_state: Optional[AggregateMarketState]) -> Decimal:
        if market_state is None:
            return self.MIN_CASH_RESERVE
        if market_state.regime == MarketRegime.HIGH_VOLATILITY:
            return self.HIGH_VOL_CASH_RESERVE
        if market_state.regime == MarketRegime.TRANSITIONAL:
            return self.TRANSITIONAL_CASH_RESERVE
        return self.MIN_CASH_RESERVE
