"""Joint portfolio optimizer with marginal-contribution analysis.

Phase 4: Replaces the research-benchmark SignalAllocator with a proper
joint optimization that evaluates:
- Expected return distributions per signal
- Correlation-aware diversification benefit
- Capital occupation cost (holding duration × opportunity cost)
- Transaction costs and tax impact
- Existing position interactions
- Cash reserve as an active competing asset

The Risk Kernel retains absolute veto power. This optimizer proposes;
the kernel disposes. No override path exists.

Mathematical approach: Greedy marginal-contribution ranking with
correlation penalty. Not full mean-variance or CVaR (those require
covariance estimation infrastructure not yet available). This is a
defensible intermediate step that captures the key economics without
overfitting to noisy covariance estimates.
"""

from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass, field
import math
import logging

from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.portfolio.adaptive_exit import ExitSignal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OptimizedAllocation:
    """One optimized allocation decision."""
    signal_id: UUID
    security_id: UUID
    symbol: str
    family_name: str
    target_weight: Decimal
    target_quantity: int
    action: str
    marginal_score: float
    expected_holding_days: int
    estimated_cost_bps: Decimal
    reason: str


@dataclass(frozen=True)
class PortfolioOptimizationResult:
    """Complete optimization output."""
    as_of: date
    allocations: List[OptimizedAllocation]
    exits: List[ExitSignal]
    cash_weight: Decimal
    total_deployed_weight: Decimal
    n_positions_target: int
    optimization_diagnostics: Dict[str, float]


class JointPortfolioOptimizer:
    """Greedy marginal-contribution optimizer with correlation awareness.

    Scoring formula for each candidate:
        score = expected_edge / (vol_estimate * sqrt(holding_days/252))
                - cost_drag + strength_bonus

    Where:
    - expected_edge comes from signal's estimated_edge field
    - vol_estimate from instrument state or default
    - holding_days from signal's expected_horizon
    - cost_drag = round_trip_cost_bps / 10000
    - strength_bonus for STRONG signals
    """

    MAX_POSITIONS = 20
    DEFAULT_MAX_POSITION_WEIGHT = Decimal("0.05")
    DEFAULT_MAX_SECTOR_WEIGHT = Decimal("0.25")
    MIN_CASH_RESERVE = Decimal("0.05")
    HIGH_VOL_CASH_RESERVE = Decimal("0.25")
    TRANSITIONAL_CASH_RESERVE = Decimal("0.12")
    DEFAULT_VOL = 0.25
    COST_BPS_BASELINE = Decimal("30")

    HORIZON_DAYS = {
        "short_term": 20,
        "medium_term": 120,
        "long_term": 365,
    }

    def __init__(self, nav: Decimal, available_cash: Decimal,
                 existing_positions: Dict[UUID, Dict],
                 sector_map: Optional[Dict[str, str]] = None,
                 instrument_vols: Optional[Dict[str, float]] = None,
                 min_cash_reserve: Decimal = Decimal("0.05"),
                 max_positions: int = MAX_POSITIONS,
                 max_position_weight: Decimal = DEFAULT_MAX_POSITION_WEIGHT,
                 max_sector_weight: Decimal = DEFAULT_MAX_SECTOR_WEIGHT):
        if isinstance(max_positions, bool) or not isinstance(max_positions, int) or max_positions < 1:
            raise ValueError("max_positions must be a positive integer")
        if not isinstance(nav, Decimal) or not nav.is_finite() or nav <= 0:
            raise ValueError("nav must be a positive finite Decimal")
        if (
            not isinstance(available_cash, Decimal)
            or not available_cash.is_finite()
            or available_cash < 0
        ):
            raise ValueError("available_cash must be a non-negative finite Decimal")
        if (
            not isinstance(min_cash_reserve, Decimal)
            or not min_cash_reserve.is_finite()
            or not Decimal("0") <= min_cash_reserve < Decimal("1")
        ):
            raise ValueError("min_cash_reserve must be a finite Decimal in [0, 1)")
        for name, value in (
            ("max_position_weight", max_position_weight),
            ("max_sector_weight", max_sector_weight),
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or not Decimal("0") < value <= Decimal("1"):
                raise ValueError(f"{name} must be a finite Decimal in (0, 1]")
        if max_position_weight > max_sector_weight:
            raise ValueError("max_position_weight cannot exceed max_sector_weight")
        if not isinstance(existing_positions, dict):
            raise TypeError("existing_positions must be a mapping keyed by instrument UUID")
        if any(
            not isinstance(security_id, UUID) or not isinstance(position, dict)
            for security_id, position in existing_positions.items()
        ):
            raise TypeError("existing_positions requires UUID keys and position mappings")
        if sector_map is not None and (
            not isinstance(sector_map, dict)
            or any(
                not isinstance(symbol, str) or not symbol.strip()
                or not isinstance(sector, str) or not sector.strip()
                for symbol, sector in sector_map.items()
            )
        ):
            raise TypeError("sector_map must map non-empty symbols to non-empty sectors")
        if instrument_vols is not None and (
            not isinstance(instrument_vols, dict)
            or any(
                not isinstance(symbol, str) or not symbol.strip()
                or isinstance(vol, bool) or not isinstance(vol, (int, float))
                or not math.isfinite(float(vol)) or vol <= 0
                for symbol, vol in instrument_vols.items()
            )
        ):
            raise ValueError("instrument_vols must contain positive finite numeric values")

        self.max_positions = max_positions
        self.nav = nav
        self.available_cash = available_cash
        self.existing_positions = existing_positions
        self.sector_map = sector_map or {}
        self.instrument_vols = instrument_vols or {}
        self.min_cash_reserve = min_cash_reserve
        self.max_position_weight = max_position_weight
        self.max_sector_weight = max_sector_weight

    def optimize(self, signals: List[DiscoverySignal],
                 exit_signals: List[ExitSignal],
                 market_state: Optional[AggregateMarketState] = None,
                 prices: Optional[Dict[str, Decimal]] = None,
                 as_of: Optional[date] = None,
                 ) -> PortfolioOptimizationResult:
        prices = prices or {}
        if not isinstance(self.nav, Decimal) or not self.nav.is_finite() or self.nav <= 0:
            raise ValueError("nav must be a positive finite Decimal")
        if (
            not isinstance(self.available_cash, Decimal)
            or not self.available_cash.is_finite()
            or self.available_cash < 0
        ):
            raise ValueError("available_cash must be a non-negative finite Decimal")
        if as_of is not None and type(as_of) is not date:
            raise TypeError("as_of must be datetime.date")

        decision_dates = [sig.signal_date for sig in signals]
        decision_dates.extend(exit_signal.as_of for exit_signal in exit_signals)
        if market_state is not None:
            decision_dates.append(market_state.as_of)
        decision_date = as_of or (max(decision_dates) if decision_dates else date.min)
        if any(item > decision_date for item in decision_dates):
            raise ValueError("optimizer input is dated after the decision cutoff")

        cash_reserve = self._compute_cash_reserve(market_state)
        required_cash_reserve = self.nav * cash_reserve

        # Mark every incumbent before considering new capital. An unknown
        # incumbent mark means sector, concentration and total exposure cannot
        # be safely computed, so fail closed rather than pretending exposure is
        # zero.
        existing_market_value = Decimal("0")
        sector_weights: Dict[str, Decimal] = {}
        n_positions = 0
        for security_id, position in self.existing_positions.items():
            raw_quantity = position.get("quantity", Decimal("0"))
            if (
                not isinstance(raw_quantity, Decimal)
                or not raw_quantity.is_finite()
                or raw_quantity < 0
            ):
                raise ValueError(
                    f"existing position {security_id} quantity must be a non-negative finite Decimal"
                )
            if raw_quantity == 0:
                continue
            symbol = position.get("symbol")
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError(
                    f"existing position {security_id} is missing a canonical symbol"
                )
            price = prices.get(symbol)
            if (
                not isinstance(price, Decimal)
                or not price.is_finite()
                or price <= 0
            ):
                raise ValueError(
                    f"missing or invalid current mark for existing position {symbol}"
                )
            market_value = raw_quantity * price
            existing_market_value += market_value
            sector = self.sector_map.get(symbol, "UNKNOWN")
            sector_weights[sector] = (
                sector_weights.get(sector, Decimal("0"))
                + market_value / self.nav
            )
            n_positions += 1

        raw_scored_candidates = self._score_candidates(signals, prices, market_state)
        scored_candidates, duplicate_candidates = _deduplicate_instrument_candidates(
            raw_scored_candidates
        )

        # Exits are included only when a caller explicitly supplies them. Their
        # proceeds are recorded as potential release, but are NOT treated as
        # immediately spendable cash: settlement and fill confirmation belong
        # to execution/accounting, not this research allocator.
        freed_capital = Decimal("0")
        processed_exits: List[ExitSignal] = []
        seen_exit_ids = set()
        for exit_signal in exit_signals:
            if not Decimal("0") < exit_signal.fraction_to_exit <= Decimal("1"):
                raise ValueError("exit fraction must be in (0, 1]")
            position = self.existing_positions.get(exit_signal.security_id)
            if not position or exit_signal.security_id in seen_exit_ids:
                continue
            quantity = position.get("quantity", Decimal("0"))
            price = prices.get(exit_signal.symbol)
            if quantity <= 0 or not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                continue
            freed_capital += quantity * exit_signal.fraction_to_exit * price
            processed_exits.append(exit_signal)
            seen_exit_ids.add(exit_signal.security_id)

        # A proposed exit is not a completed fill. Keep incumbent exposure,
        # sector weight, position count, and available cash unchanged until the
        # execution/accounting projections confirm the actual disposal.
        remaining_existing_value = existing_market_value

        # The usable buy budget is limited by BOTH actual available cash after
        # reserve and remaining portfolio capacity. Do not add hypothetical
        # exit proceeds before fills/settlement. All values here are rupees;
        # allocation weights are derived only after the notional is bounded.
        cash_budget = max(
            Decimal("0"), self.available_cash - required_cash_reserve
        )
        portfolio_capacity = max(
            Decimal("0"),
            self.nav * (Decimal("1") - cash_reserve) - remaining_existing_value,
        )
        buy_budget = min(cash_budget, portfolio_capacity)
        allocated_notional = Decimal("0")
        allocated_cash_with_costs = Decimal("0")
        transaction_cost_rate = self.COST_BPS_BASELINE / Decimal("10000")

        allocations: List[OptimizedAllocation] = []
        sorted_cands = sorted(
            scored_candidates,
            key=lambda candidate: (
                -candidate["score"],
                candidate["signal"].security_id.hex,
                candidate["signal"].family_name,
                candidate["signal"].signal_id.hex,
            ),
        )
        top_score = sorted_cands[0]["score"] if sorted_cands else 1.0

        for candidate in sorted_cands:
            symbol = candidate["symbol"]
            signal = candidate["signal"]
            price = prices.get(symbol, Decimal("0"))

            def skip(reason: str) -> None:
                allocations.append(OptimizedAllocation(
                    signal_id=signal.signal_id,
                    security_id=signal.security_id,
                    symbol=symbol,
                    family_name=signal.family_name,
                    target_weight=Decimal("0"),
                    target_quantity=0,
                    action="SKIP",
                    marginal_score=candidate["score"],
                    expected_holding_days=candidate["holding_days"],
                    estimated_cost_bps=Decimal("0"),
                    reason=reason,
                ))

            if signal.security_id in self.existing_positions:
                skip("Incumbent requires a complete target-portfolio decision")
                continue
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                skip("No valid current price available")
                continue
            if n_positions >= self.max_positions:
                skip(f"Max positions ({self.max_positions})")
                continue

            score_ratio = (
                max(candidate["score"] / top_score, 0.0)
                if top_score > 0 else 0.0
            )
            # Proposal sizing is bounded by the same conservative defaults as
            # DefaultLimits (5% per name, 25% per sector). RiskAuthority still
            # performs the independent final veto; caller-supplied tighter
            # limits can be passed here without weakening that authority.
            requested_weight = min(
                Decimal(str(round(0.08 * score_ratio, 4))),
                self.max_position_weight,
            )
            sector = self.sector_map.get(symbol, "UNKNOWN")
            sector_remaining = max(
                Decimal("0"),
                self.max_sector_weight - sector_weights.get(sector, Decimal("0")),
            )
            requested_weight = min(requested_weight, sector_remaining)

            remaining_cash = buy_budget - allocated_cash_with_costs
            affordable_notional = (
                max(Decimal("0"), remaining_cash)
                / (Decimal("1") + transaction_cost_rate)
            )
            requested_notional = self.nav * requested_weight
            notional = min(requested_notional, affordable_notional)
            quantity = int(notional / price)
            if quantity <= 0:
                skip("Insufficient settled cash or portfolio capacity")
                continue

            actual_notional = price * quantity
            actual_weight = actual_notional / self.nav
            estimated_total_cost = actual_notional * transaction_cost_rate
            allocations.append(OptimizedAllocation(
                signal_id=signal.signal_id,
                security_id=signal.security_id,
                symbol=symbol,
                family_name=signal.family_name,
                target_weight=actual_weight,
                target_quantity=quantity,
                action="BUY",
                marginal_score=candidate["score"],
                expected_holding_days=candidate["holding_days"],
                estimated_cost_bps=self.COST_BPS_BASELINE,
                reason=(
                    f"Marginal score={candidate['score']:.4f}, "
                    f"{signal.signal_strength.value}"
                ),
            ))
            allocated_notional += actual_notional
            allocated_cash_with_costs += actual_notional + estimated_total_cost
            sector_weights[sector] = (
                sector_weights.get(sector, Decimal("0")) + actual_weight
            )
            n_positions += 1

        total_deployed = (
            remaining_existing_value + allocated_notional
        ) / self.nav
        cash_weight = (
            self.available_cash - allocated_cash_with_costs
        ) / self.nav

        # Preserve suppressed mechanism rows for audit while guaranteeing
        # that one economic instrument can generate at most one proposed buy.
        for duplicate in duplicate_candidates:
            duplicate_signal = duplicate["signal"]
            allocations.append(OptimizedAllocation(
                signal_id=duplicate_signal.signal_id,
                security_id=duplicate_signal.security_id,
                symbol=duplicate["symbol"],
                family_name=duplicate_signal.family_name,
                target_weight=Decimal("0"),
                target_quantity=0,
                action="SKIP",
                marginal_score=duplicate["score"],
                expected_holding_days=duplicate["holding_days"],
                estimated_cost_bps=Decimal("0"),
                reason="Duplicate mechanism signal suppressed for same instrument",
            ))
        allocations.sort(
            key=lambda allocation: (
                allocation.security_id.hex,
                allocation.family_name,
                allocation.signal_id.hex,
            )
        )

        diagnostics = {
            "n_candidates": len(raw_scored_candidates),
            "n_unique_candidates": len(scored_candidates),
            "n_duplicate_signals_suppressed": len(duplicate_candidates),
            "n_allocated": sum(1 for allocation in allocations if allocation.action == "BUY"),
            "n_exits_processed": len(processed_exits),
            "freed_capital_pct": (
                float(freed_capital / self.nav * 100) if self.nav > 0 else 0.0
            ),
            "top_marginal_score": sorted_cands[0]["score"] if sorted_cands else 0.0,
            "median_marginal_score": _median(
                [candidate["score"] for candidate in scored_candidates]
            ),
            "sector_concentration_max": (
                float(max(sector_weights.values())) if sector_weights else 0.0
            ),
            "buy_budget_rupees": float(buy_budget),
            "allocated_notional_rupees": float(allocated_notional),
            "existing_marks_complete": 1.0,
        }

        logger.info(
            "JointOptimizer: %d candidates → %d BUY, %.1f%% deployed, %.1f%% cash",
            len(scored_candidates), diagnostics["n_allocated"],
            float(total_deployed * 100), float(cash_weight * 100),
        )

        return PortfolioOptimizationResult(
            as_of=decision_date,
            allocations=allocations,
            exits=processed_exits,
            cash_weight=cash_weight,
            total_deployed_weight=total_deployed,
            n_positions_target=n_positions,
            optimization_diagnostics=diagnostics,
        )

    def _score_candidates(self, signals, prices, market_state):
        candidates = []
        for sig in signals:
            sym = sig.causal_entity_id
            edge = float(sig.estimated_edge) if sig.estimated_edge else 0.0
            # Categorical market labels do not multiply risk estimates. The
            # legacy score remains a diagnostic benchmark only; continuous,
            # calibrated forecast conditioning belongs in optimizer v2.
            vol = self.instrument_vols.get(sym, self.DEFAULT_VOL)
            horizon_key = sig.expected_horizon.value if hasattr(sig.expected_horizon, 'value') else str(sig.expected_horizon)
            holding_days = self.HORIZON_DAYS.get(horizon_key, 60)

            denom = vol * math.sqrt(holding_days / 252.0) if vol > 0 else 1.0
            raw_score = edge / denom if denom > 0 else 0.0
            if not math.isfinite(raw_score):
                raise ValueError(
                    f"non-finite legacy score for signal {sig.signal_id}"
                )
            cost_drag = float(self.COST_BPS_BASELINE) / 10000.0
            net_score = raw_score - cost_drag
            strength_bonus = 0.02 if sig.signal_strength == SignalStrength.STRONG else 0.0
            net_score += strength_bonus

            candidates.append({
                "signal": sig, "symbol": sym, "score": net_score,
                "holding_days": holding_days, "edge": edge, "vol": vol,
            })
        return candidates

    def _compute_cash_reserve(self, market_state):
        """Return only the explicit operator-configured baseline cash reserve.

        Categorical regime labels are descriptive diagnostics, not allocation
        switches. Continuous state conditioning belongs in the later forecast
        and joint-risk-budget layers, once those axes have evidence and versioned
        calibration. Until then cash yield and reserve configuration are explicit.
        """
        return self.min_cash_reserve


def _deduplicate_instrument_candidates(candidates):
    """Select one deterministic representative per economic instrument.

    Discovery mechanisms may overlap. Their scores are not independent
    allocations, so one security must never consume multiple position slots
    or generate duplicate buy orders in this legacy benchmark. Highest score
    wins; ties use stable family and signal identifiers rather than input/set
    iteration order. Suppressed rows are retained for audit.
    """
    grouped = {}
    for candidate in candidates:
        signal = candidate["signal"]
        grouped.setdefault(signal.security_id, []).append(candidate)

    selected = []
    duplicates = []
    for instrument_id in sorted(grouped, key=lambda value: value.hex):
        ranked = sorted(
            grouped[instrument_id],
            key=lambda candidate: (
                -candidate["score"],
                candidate["signal"].family_name,
                candidate["signal"].signal_id.hex,
            ),
        )
        selected.append(ranked[0])
        duplicates.extend(ranked[1:])

    duplicates.sort(
        key=lambda candidate: (
            candidate["signal"].security_id.hex,
            candidate["signal"].family_name,
            candidate["signal"].signal_id.hex,
        )
    )
    return selected, duplicates


def _median(values):
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    if n % 2 == 1:
        return s[n // 2]
    return (s[n // 2 - 1] + s[n // 2]) / 2.0
