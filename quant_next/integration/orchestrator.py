"""Trading orchestrator: wires discovery → market state → optimizer → execution.

This is the central coordination layer. It does NOT make trading decisions
itself — it delegates to discovery families for signals, the joint optimizer
for allocation, and the Risk Kernel for authorization. Every order passes
through the kernel before reaching the broker.

Feedback loop: outcomes are recorded in OpportunityRegistry for future
learning. The orchestrator never modifies production logic autonomously.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Dict, List, Optional, Any, Callable
from uuid import UUID
from dataclasses import dataclass, field
import logging

from quant_next.discovery.base import (
    DiscoveryFamily, DiscoverySignal, resolve_instrument_uuid,
)
from quant_next.market_state.aggregate import compute_aggregate_state, AggregateMarketState
from quant_next.market_state.instrument import compute_instrument_state, InstrumentState
from quant_next.portfolio.joint_optimizer import JointPortfolioOptimizer, PortfolioOptimizationResult
from quant_next.portfolio.adaptive_exit import AdaptiveExitEngine, ExitSignal
from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.research.opportunity_registry import OpportunityRegistry, OpportunityRecord, OpportunityOutcome
from quant_next.research.mechanism_registry import MechanismRegistry

logger = logging.getLogger(__name__)


class DiscoveryScanError(RuntimeError):
    """Raised when discovery is incomplete or returns invalid PIT evidence.

    A failed discovery family invalidates the day's candidate universe. The
    orchestrator must not optimise, evaluate adaptive exits, or submit orders
    from a partial scan.
    """

    def __init__(self, family_name: str, reason: str):
        self.family_name = family_name
        self.reason = reason
        super().__init__(f"Discovery family {family_name!r} failed closed: {reason}")


def _validate_market_inputs(
    as_of: date,
    adjusted_prices: Dict[str, list],
    current_prices: Dict[str, Decimal],
    universe: set,
) -> None:
    """Reject malformed daily-price snapshots before state or discovery use.

    Daily series must be strictly chronological and unique by session. Future
    rows are permitted only as a sorted suffix; downstream consumers apply the
    decision cutoff. Prices are positive finite Decimals to avoid NaN, binary
    float, zero-denominator, and non-deterministic arithmetic paths.
    """
    if type(as_of) is not date:
        raise TypeError("as_of must be a datetime.date session cutoff")
    if not isinstance(adjusted_prices, dict):
        raise TypeError("adjusted_prices must be a symbol-to-series mapping")
    if not isinstance(current_prices, dict):
        raise TypeError("current_prices must be a symbol-to-Decimal mapping")
    if not isinstance(universe, (set, frozenset)):
        raise TypeError("universe must be a set of PIT-eligible symbols")
    invalid_symbols = [
        symbol for symbol in universe
        if not isinstance(symbol, str) or not symbol.strip()
    ]
    if invalid_symbols:
        raise ValueError("universe contains an empty or invalid symbol")

    for symbol, series in adjusted_prices.items():
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("adjusted_prices contains an empty or invalid symbol")
        if not isinstance(series, (list, tuple)):
            raise TypeError(f"price series for {symbol} must be a list or tuple")
        previous_date = None
        for index, observation in enumerate(series):
            if not isinstance(observation, (list, tuple)) or len(observation) != 2:
                raise ValueError(
                    f"price observation {index} for {symbol} must be (date, Decimal)"
                )
            observation_date, price = observation
            if type(observation_date) is not date:
                raise TypeError(
                    f"price observation date for {symbol} must be datetime.date"
                )
            if previous_date is not None and observation_date <= previous_date:
                raise ValueError(
                    f"price dates for {symbol} must be strictly increasing and unique"
                )
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError(
                    f"price for {symbol} on {observation_date} must be a positive finite Decimal"
                )
            previous_date = observation_date

    for symbol, price in current_prices.items():
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("current_prices contains an empty or invalid symbol")
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            raise ValueError(
                f"current price for {symbol} must be a positive finite Decimal"
            )

    # The current mark has no independent timestamp in this interface. For
    # every universe symbol it must therefore equal the latest historical
    # observation eligible at the decision cutoff. This prevents a future
    # close being smuggled into sizing through a separate price dictionary.
    for symbol in universe:
        if symbol not in current_prices:
            continue  # Missing price means the candidate is not priceable today.
        eligible = [
            (observation_date, price)
            for observation_date, price in adjusted_prices.get(symbol, [])
            if observation_date <= as_of
        ]
        if not eligible:
            raise ValueError(
                f"current price for {symbol} has no point-in-time history on or before {as_of}"
            )
        if current_prices[symbol] != eligible[-1][1]:
            raise ValueError(
                f"current price for {symbol} does not match the latest point-in-time "
                f"close on or before {as_of}"
            )


def _normalize_existing_positions(
    raw_positions: Dict[Any, Dict[str, Any]],
    instrument_ids: Optional[Dict[str, UUID]],
    current_prices: Dict[str, Decimal],
) -> Dict[UUID, Dict[str, Any]]:
    """Normalize the paper API's string UUID keys and attach verified marks.

    PaperTradingEngine serializes position keys to strings for inspection and
    the tax-lot ledger does not persist exchange symbols. The orchestrator must
    restore canonical UUID keys and resolve each symbol only through the
    caller's PIT instrument map. Ambiguous or unmarked holdings reject sizing.
    """
    if not isinstance(raw_positions, dict):
        raise TypeError("portfolio positions must be a mapping")

    symbols_by_instrument: Dict[UUID, List[str]] = {}
    for symbol, raw_id in (instrument_ids or {}).items():
        try:
            instrument_id = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(
                f"invalid PIT instrument ID for universe symbol {symbol!r}"
            ) from exc
        symbols_by_instrument.setdefault(instrument_id, []).append(symbol)

    normalized: Dict[UUID, Dict[str, Any]] = {}
    for raw_id, raw_position in raw_positions.items():
        try:
            instrument_id = (
                raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
            )
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"invalid portfolio instrument key: {raw_id!r}") from exc
        if instrument_id in normalized:
            raise ValueError(
                f"duplicate portfolio position for instrument {instrument_id}"
            )
        if not isinstance(raw_position, dict):
            raise TypeError(
                f"portfolio position {instrument_id} must be a mapping"
            )

        position = dict(raw_position)
        symbol = position.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            candidates = sorted(
                candidate
                for candidate in symbols_by_instrument.get(instrument_id, [])
                if candidate in current_prices
            )
            if len(candidates) != 1:
                raise ValueError(
                    f"cannot resolve a unique current PIT symbol/mark for "
                    f"existing instrument {instrument_id}; candidates={candidates}"
                )
            symbol = candidates[0]

        mark = current_prices.get(symbol)
        if (
            not isinstance(mark, Decimal)
            or not mark.is_finite()
            or mark <= 0
        ):
            raise ValueError(
                f"existing position {instrument_id} has no valid current mark for {symbol}"
            )
        position["symbol"] = symbol
        normalized[instrument_id] = position

    return normalized


@dataclass
class OrchestratorConfig:
    """Configuration for the trading orchestrator."""
    initial_cash: Decimal = Decimal("1000000")
    max_positions: int = 20
    min_cash_reserve: Decimal = Decimal("0.05")
    enable_adaptive_exits: bool = True
    # Rule-based exits remain diagnostics until the joint target-portfolio
    # optimizer owns the complete decision. Explicit opt-in is benchmark-only.
    allow_legacy_adaptive_exit_execution: bool = False
    enable_market_state: bool = True
    record_outcomes: bool = True
    # Legacy DiscoverySignal.estimated_edge is an uncalibrated heuristic. It
    # is diagnostic by default and cannot submit new-risk orders unless an
    # operator explicitly opts into a synthetic/research benchmark run.
    allow_legacy_heuristic_execution: bool = False


class TradingOrchestrator:
    """Coordinates the full trading pipeline with Risk Kernel authority."""

    def __init__(self, config: OrchestratorConfig,
                 families: List[DiscoveryFamily],
                 sector_map: Optional[Dict[str, str]] = None):
        self.config = config
        self.families = families
        self.sector_map = sector_map or {}
        self._engine: Optional[PaperTradingEngine] = None
        self._registry = OpportunityRegistry()
        self._mechanism_registry = MechanismRegistry()
        self._mechanism_spec_ids: Dict[str, UUID] = {}
        self._entry_dates: Dict[UUID, date] = {}
        self._entry_theses: Dict[UUID, str] = {}
        self._entry_families: Dict[UUID, str] = {}
        self._last_optimization: Optional[PortfolioOptimizationResult] = None

    def initialize(self, engine: PaperTradingEngine) -> None:
        # Register each mechanism's complete, versioned hypothesis before the
        # first scan. A signal must never masquerade as its own mechanism spec.
        for family in self.families:
            family_name = getattr(family, "family_name", type(family).__name__)
            spec_factory = getattr(family, "get_mechanism_spec", None)
            if not callable(spec_factory):
                continue  # Non-production test doubles cannot emit recordable signals.
            spec = spec_factory()
            issues = spec.validate_completeness()
            if issues:
                raise ValueError(
                    f"Mechanism {family_name!r} has an incomplete specification: "
                    + "; ".join(issues)
                )
            prior_id = self._mechanism_spec_ids.get(family_name)
            if prior_id is not None:
                prior = self._mechanism_registry.get(prior_id)
                if prior is None or prior.compute_hash() != spec.compute_hash():
                    raise ValueError(
                        f"Conflicting mechanism specs share family name {family_name!r}"
                    )
                continue
            spec_id = self._mechanism_registry.register(spec)
            self._mechanism_spec_ids[family_name] = spec_id

        self._engine = engine
        logger.info(
            "Orchestrator initialized with %d discovery families and %d registered mechanisms",
            len(self.families),
            len(self._mechanism_spec_ids),
        )

    def run_day(self, as_of: date,
                adjusted_prices: Dict[str, list],
                universe: set,
                current_prices: Dict[str, Decimal],
                instrument_ids: Optional[Dict[str, UUID]] = None,
                ) -> Dict[str, Any]:
        if self._engine is None:
            raise RuntimeError("Must call initialize() before run_day()")

        # Never expose a previous day's optimization as the current result if
        # this decision day fails input, discovery, or accounting validation.
        self._last_optimization = None
        _validate_market_inputs(as_of, adjusted_prices, current_prices, universe)

        # Step 1: Market state
        market_state = None
        instrument_states: Dict[str, InstrumentState] = {}
        if self.config.enable_market_state:
            market_state = compute_aggregate_state(adjusted_prices, as_of)
            for sym in universe:
                series = adjusted_prices.get(sym, [])
                if series:
                    instrument_states[sym] = compute_instrument_state(sym, series, as_of)

        # Step 2: Discovery (sector_map passed through for T1 Rotation)
        all_signals: List[DiscoverySignal] = []
        if universe and instrument_ids is None:
            raise ValueError(
                "instrument_ids are required for non-empty discovery universes; "
                "provide IDs from the PIT security master"
            )
        md = {
            "adjusted_prices": adjusted_prices,
            "universe": universe,
            "instrument_ids": instrument_ids or {},
        }
        # Validate the complete universe identity map before invoking any
        # family. A partially identified universe is not a valid scan input.
        unresolved = sorted(
            symbol for symbol in universe
            if resolve_instrument_uuid(md, symbol) is None
        )
        if unresolved:
            preview = ", ".join(unresolved[:10])
            raise ValueError(
                "PIT instrument IDs are missing or invalid for universe symbols: "
                f"{preview}"
            )
        permitted_instrument_ids = {
            resolve_instrument_uuid(md, symbol) for symbol in universe
        }
        if self.sector_map:
            md["sector_map"] = self.sector_map
        seen_signal_ids = set()
        for family in self.families:
            family_name = getattr(family, "family_name", type(family).__name__)
            try:
                sigs = family.scan(md, {}, as_of)
            except Exception as exc:
                logger.exception(
                    "Discovery family %s failed; aborting decision day",
                    family_name,
                )
                raise DiscoveryScanError(family_name, str(exc)) from exc

            if not isinstance(sigs, list):
                raise DiscoveryScanError(
                    family_name,
                    f"scan must return a list, got {type(sigs).__name__}",
                )

            for sig in sigs:
                if not isinstance(sig, DiscoverySignal):
                    raise DiscoveryScanError(
                        family_name,
                        f"scan returned unsupported item {type(sig).__name__}",
                    )
                if sig.family_name != family_name:
                    raise DiscoveryScanError(
                        family_name,
                        f"signal family_name mismatch: {sig.family_name!r}",
                    )
                if sig.signal_date > as_of:
                    raise DiscoveryScanError(
                        family_name,
                        f"signal dated {sig.signal_date} is after decision date {as_of}",
                    )
                if sig.security_id not in permitted_instrument_ids:
                    raise DiscoveryScanError(
                        family_name,
                        "signal security_id is outside the supplied PIT universe",
                    )
                if sig.signal_id in seen_signal_ids:
                    raise DiscoveryScanError(
                        family_name,
                        f"duplicate signal_id {sig.signal_id}",
                    )
                if sig.causal_event_date is not None and sig.causal_event_date.date() > as_of:
                    raise DiscoveryScanError(
                        family_name,
                        "causal event date is after the decision date",
                    )
                if sig.confidence_score is not None:
                    try:
                        confidence = float(sig.confidence_score)
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise DiscoveryScanError(
                            family_name, "confidence_score is not numeric"
                        ) from exc
                    if not (0.0 <= confidence <= 1.0) or confidence != confidence or confidence in (float("inf"), float("-inf")):
                        raise DiscoveryScanError(
                            family_name, "confidence_score must be finite and in [0, 1]"
                        )
                if sig.estimated_edge is not None:
                    if not isinstance(sig.estimated_edge, Decimal) or not sig.estimated_edge.is_finite():
                        raise DiscoveryScanError(
                            family_name, "estimated_edge must be a finite Decimal"
                        )
                if (
                    sig.causal_source_type is not None
                    and sig.causal_event_date is not None
                    and not sig.causal_entity_id.strip()
                ):
                    raise DiscoveryScanError(
                        family_name,
                        "causal source event requires a non-empty causal entity ID",
                    )
                if (
                    self.config.record_outcomes
                    and family_name not in self._mechanism_spec_ids
                ):
                    raise DiscoveryScanError(
                        family_name,
                        "no complete registered mechanism specification exists",
                    )
                seen_signal_ids.add(sig.signal_id)
                all_signals.append(sig)

        # Register the full discovery opportunity set before optimisation or
        # execution. Each record references its real mechanism spec/version.
        # Missing capacity stays None; zero is not a substitute for unknown.
        if self.config.record_outcomes:
            for signal in all_signals:
                family_name = signal.family_name
                spec_id = self._mechanism_spec_ids[family_name]
                spec = self._mechanism_registry.get(spec_id)
                if spec is None:
                    raise DiscoveryScanError(
                        family_name, "registered mechanism specification disappeared"
                    )
                capacity = spec.capacity_estimate
                if capacity is None:
                    capacity_is_known = False
                elif (
                    isinstance(capacity, Decimal)
                    and capacity.is_finite()
                    and capacity > 0
                ):
                    capacity_is_known = True
                else:
                    raise DiscoveryScanError(
                        family_name,
                        "mechanism capacity estimate must be a positive finite Decimal or None",
                    )
                if not capacity_is_known:
                    capacity = None
                try:
                    record = signal.to_opportunity_record(
                        mechanism_spec_id=spec_id,
                        estimated_capacity=capacity,
                    )
                    record.discovered_at = datetime.now(timezone.utc)
                    record.metadata.update({
                        "mechanism_spec_version": spec.version,
                        "mechanism_content_hash": spec.content_hash,
                        "decision_cutoff": as_of.isoformat(),
                        "estimated_capacity_status": (
                            "provided_by_spec" if capacity_is_known
                            else "unknown_not_provided"
                        ),
                    })
                    if (
                        signal.causal_source_type is not None
                        and signal.causal_event_date is not None
                    ):
                        source_id = self._registry.deduplicator.register_source(
                            source_type=signal.causal_source_type,
                            entity_id=signal.causal_entity_id,
                            event_date=signal.causal_event_date,
                            description=f"{family_name}: {signal.thesis[:80]}",
                        )
                        record.causal_source_id = source_id
                    self._registry.register(record)
                    if record.causal_source_id is not None:
                        self._registry.deduplicator.link_observation(
                            record.opportunity_id,
                            record.causal_source_id,
                            family_name,
                        )
                except Exception as exc:
                    logger.exception(
                        "Could not record discovery opportunity %s; aborting decision day",
                        signal.signal_id,
                    )
                    raise DiscoveryScanError(
                        family_name, f"opportunity evidence recording failed: {exc}"
                    ) from exc

        # Normalize the public portfolio-state representation (string UUID
        # keys) back to canonical IDs and resolve ledger lots to current PIT
        # symbols/marks before adaptive analysis or portfolio sizing.
        raw_existing = self._engine.get_portfolio_state().get("positions", {})
        existing = _normalize_existing_positions(
            raw_existing, instrument_ids, current_prices
        )

        # Step 3: Adaptive exits
        exit_signals: List[ExitSignal] = []
        if self.config.enable_adaptive_exits:
            positions = existing
            current_sigs_by_sym = {s.causal_entity_id: s for s in all_signals}
            strong_count = sum(1 for s in all_signals if s.signal_strength.value == "strong")
            exit_engine = AdaptiveExitEngine(
                entry_dates=self._entry_dates,
                entry_theses=self._entry_theses,
                entry_families=self._entry_families,
            )
            exit_signals = exit_engine.evaluate_exits(
                positions, current_sigs_by_sym, instrument_states, as_of,
                competing_signal_count=strong_count,
            )

        # Step 4: Joint optimization
        nav = self._engine.portfolio.current_nav
        cash = self._engine.portfolio.available_cash
        # Missing/zero realised volatility is not a valid measured risk input.
        # Omit it so the optimizer uses its conservative documented fallback.
        vols = {
            sym: st.realized_vol_20d
            for sym, st in instrument_states.items()
            if st.realized_vol_20d is not None and st.realized_vol_20d > 0
        }

        optimizer = JointPortfolioOptimizer(
            nav=nav, available_cash=cash, existing_positions=existing,
            sector_map=self.sector_map, instrument_vols=vols,
            min_cash_reserve=self.config.min_cash_reserve,
            max_positions=self.config.max_positions,
        )
        optimization_exit_signals = (
            exit_signals if self.config.allow_legacy_adaptive_exit_execution else []
        )
        opt_result = optimizer.optimize(
            all_signals,
            optimization_exit_signals,
            market_state,
            current_prices,
            as_of=as_of,
        )
        self._last_optimization = opt_result

        # Step 5: Execute through engine (Risk Kernel gates every order).
        # The existing ranker consumes uncalibrated estimated_edge, so it is
        # quarantined from new-risk execution unless the caller explicitly opts
        # into this legacy benchmark path. Calibrated forecasts are not yet wired.
        orders_submitted = 0
        if self.config.allow_legacy_heuristic_execution:
            for alloc in opt_result.allocations:
                if alloc.action != "BUY" or alloc.target_quantity <= 0:
                    continue
                price = current_prices.get(alloc.symbol, Decimal("0"))
                if price <= 0:
                    continue
                oid = self._engine.submit_order(
                    security_id=alloc.security_id, side="buy",
                    quantity=Decimal(str(alloc.target_quantity)),
                    price=price, order_type="limit",
                )
                if oid is not None:
                    orders_submitted += 1
                    self._entry_dates[alloc.security_id] = as_of
                    self._entry_theses[alloc.security_id] = alloc.reason
                    self._entry_families[alloc.security_id] = alloc.family_name
        elif opt_result.allocations:
            logger.warning(
                "Legacy greedy allocations are diagnostic only: new-risk orders "
                "are disabled until calibrated DistributionalForecasts feed the "
                "joint portfolio engine."
            )

        # Rule-based exits are advisory by default. Until the canonical joint
        # optimizer controls the complete target portfolio, executing these
        # independently can contradict portfolio-wide allocation decisions.
        exit_orders_submitted = 0
        if self.config.allow_legacy_adaptive_exit_execution:
            for es in exit_signals:
                pos = existing.get(es.security_id)
                if not pos:
                    continue
                qty = pos.get("quantity", Decimal("0")) * es.fraction_to_exit
                price = current_prices.get(es.symbol, Decimal("0"))
                if qty > 0 and price > 0:
                    order_id = self._engine.submit_order(
                        security_id=es.security_id, side="sell",
                        quantity=qty, price=price, order_type="limit",
                    )
                    if order_id is not None:
                        orders_submitted += 1
                        exit_orders_submitted += 1
        elif exit_signals:
            logger.warning(
                "%d adaptive exit signals retained for diagnostics; independent "
                "legacy exit execution is disabled until joint portfolio "
                "optimization is authoritative.",
                len(exit_signals),
            )

        summary = {
            "as_of": as_of.isoformat(),
            "n_signals": len(all_signals),
            "n_exits": len(exit_signals),
            "n_orders_submitted": orders_submitted,
            "n_exit_orders_submitted": exit_orders_submitted,
            "cash_weight": float(opt_result.cash_weight),
            "deployed_weight": float(opt_result.total_deployed_weight),
            "market_regime": market_state.regime.value if market_state else "disabled",
            "diagnostics": opt_result.optimization_diagnostics,
        }
        logger.info("Orchestrator day %s: %d signals, %d exits, %d orders",
                     as_of, len(all_signals), len(exit_signals), orders_submitted)
        return summary

    @property
    def registry(self) -> OpportunityRegistry:
        return self._registry

    @property
    def mechanism_registry(self) -> MechanismRegistry:
        return self._mechanism_registry

    @property
    def last_optimization(self) -> Optional[PortfolioOptimizationResult]:
        return self._last_optimization
