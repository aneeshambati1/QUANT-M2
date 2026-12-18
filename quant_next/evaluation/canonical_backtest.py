"""Canonical historical runner using the exact paper-decision stack.

The runner consumes explicit PIT sessions and reuses PaperTradingBot ->
ScenarioPortfolioOptimizer -> RiskAuthority -> PaperBroker -> accounting. It
never manufactures forecasts, quotes, benchmarks or missing market data.

Benchmark and realized outcomes are excluded from decision hashes and are
never passed to the strategy call.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date, datetime
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Tuple
from uuid import UUID, uuid4, uuid5

from quant_next.bot.paper_bot import PaperBotConfig, PaperMarketQuote, PaperTradingBot
from quant_next.discovery.base import DiscoverySignal
from quant_next.discovery.forecast import DistributionalForecast
from quant_next.evaluation.experiment_manifest import ExperimentManifest
from quant_next.evaluation.trial_ledger import SQLiteTrialLedger
from quant_next.paper.broker import PaperBrokerConfig
from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.portfolio.scenario_generation import (
    HistoricalReturnObservation,
    PITHistoricalReturnPanel,
)
from quant_next.market_state.axes import MarketStateAxes
from quant_next.market_state.aggregate import AggregateMarketState
from quant_next.portfolio.strategy_regime_router import (
    STRATEGY_ROUTE_VERSION,
    route_for_market_state,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_PANEL_NAMESPACE = UUID("9ea6b4af-dbd2-5f57-b9fb-2212c7f5c884")


class CanonicalBacktestRejected(RuntimeError):
    """The run was rejected before a performance conclusion could be recorded."""


def _stable(value: Any) -> Any:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite Decimal in a decision payload")
        return format(value, "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return {item.name: _stable(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _stable(value[key]) for key in sorted(value, key=lambda item: str(item))}
    if isinstance(value, (tuple, list)):
        return [_stable(item) for item in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("non-finite float in a decision payload")
        return repr(value)
    return str(value)


def _sha256(value: Any) -> str:
    payload = json.dumps(
        _stable(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_pit_return_panel(
    *,
    cutoff_at: datetime,
    provenance_ref: str,
    instrument_ids: Tuple[UUID, ...],
    observations: Sequence[HistoricalReturnObservation],
) -> PITHistoricalReturnPanel:
    """Select the latest revision of each session known at cutoff_at.

    Later-published corrections and future sessions are excluded. Every row
    must carry an explicit timezone-aware available_at timestamp; unknown
    availability is not assumed to be known. Conflicting rows with the same
    session and availability timestamp fail closed.
    """
    if not isinstance(cutoff_at, datetime) or cutoff_at.tzinfo is None or cutoff_at.utcoffset() is None:
        raise ValueError("cutoff_at must be timezone-aware")
    if not isinstance(provenance_ref, str) or not provenance_ref.strip():
        raise ValueError("provenance_ref is required")
    if not isinstance(observations, Sequence) or not observations:
        raise ValueError("observations must be a non-empty sequence")

    selected: dict[date, HistoricalReturnObservation] = {}
    for row in observations:
        if not isinstance(row, HistoricalReturnObservation):
            raise TypeError("observations must contain HistoricalReturnObservation values")
        # A clearly future session is excluded even when its publisher
        # timestamp is absent; a past-session row with unknown availability
        # remains a hard failure rather than being treated as point-in-time.
        if row.session_date > cutoff_at.date():
            continue
        if row.available_at is None:
            raise CanonicalBacktestRejected(
                f"availability timestamp is missing for session {row.session_date}"
            )
        if row.available_at > cutoff_at:
            continue
        prior = selected.get(row.session_date)
        if prior is None or row.available_at > prior.available_at:
            selected[row.session_date] = row
        elif row.available_at == prior.available_at:
            raise CanonicalBacktestRejected(
                f"ambiguous same-time revisions for session {row.session_date}"
            )

    rows = tuple(selected[key] for key in sorted(selected))
    if not rows:
        raise CanonicalBacktestRejected("no historical returns were available at the requested cutoff")
    # Snapshot identity is derived from PIT content only. Archive location or
    # later archive revisions are provenance, not strategy inputs.
    snapshot_hash = _sha256({
        "cutoff_at": cutoff_at,
        "instrument_ids": instrument_ids,
        "observations": rows,
    })
    return PITHistoricalReturnPanel(
        snapshot_id=uuid5(_PANEL_NAMESPACE, snapshot_hash),
        cutoff_at=cutoff_at,
        provenance_ref=provenance_ref,
        instrument_ids=instrument_ids,
        observations=rows,
    )


def pit_panel_decision_hash(panel: PITHistoricalReturnPanel) -> str:
    """Stable hash of PIT values, excluding random IDs and archive provenance."""
    if not isinstance(panel, PITHistoricalReturnPanel):
        raise TypeError("panel must be a PITHistoricalReturnPanel")
    return _sha256({
        "cutoff_at": panel.cutoff_at,
        "instrument_ids": panel.instrument_ids,
        "observations": panel.observations,
    })


def _forecast_decision_payload(forecast: DistributionalForecast) -> dict[str, Any]:
    """Return economic forecast content without generated identity fields."""
    return {
        "instrument_id": forecast.instrument_id,
        "cutoff_at": forecast.cutoff_at,
        "model_version": forecast.model_version,
        "feature_version": forecast.feature_version,
        "data_grade": forecast.data_grade,
        "out_of_distribution_score": forecast.out_of_distribution_score,
        "estimated_round_trip_cost": forecast.estimated_round_trip_cost,
        "horizons": forecast.horizons,
        "invalidation_triggers": forecast.invalidation_triggers,
    }


@dataclass(frozen=True)
class CanonicalBacktestSession:
    """One fully materialized point-in-time decision session."""

    decision_at: datetime
    quotes: Tuple[PaperMarketQuote, ...]
    forecasts: Tuple[DistributionalForecast, ...]
    return_panel: PITHistoricalReturnPanel
    sector_by_security: Mapping[UUID, str]
    tax_cost_rate_on_sales: Mapping[UUID, Decimal]
    tax_estimate_source_ref: str
    tax_policy_grade: str
    data_snapshot_id: str
    market_snapshot_id: str
    market_provenance_ref: str
    coverage_grade: str
    delisted_security_count: int
    cash_return_label: str
    nifty_500_tri_return: Decimal
    nifty_500_tri_source_ref: str
    investable_universe_return: Decimal
    investable_universe_source_ref: str
    market_state_axes: Optional[MarketStateAxes] = None
    aggregate_market_state: Optional[AggregateMarketState] = None
    discovery_signals: Tuple[DiscoverySignal, ...] = ()
    aggregate_market_state_knowledge_cutoff: Optional[datetime] = None
    aggregate_market_state_source_ref: Optional[str] = None
    aggregate_market_state_source_sha256: Optional[str] = None
    discovery_source_ref: Optional[str] = None
    discovery_source_sha256: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.decision_at, datetime) or self.decision_at.tzinfo is None or self.decision_at.utcoffset() is None:
            raise ValueError("decision_at must be timezone-aware")
        if not isinstance(self.return_panel, PITHistoricalReturnPanel):
            raise TypeError("return_panel must be a PITHistoricalReturnPanel")
        if self.return_panel.cutoff_at > self.decision_at:
            raise CanonicalBacktestRejected("return-panel cutoff is newer than the decision")
        if any(row.cash_return != _ZERO for row in self.return_panel.observations):
            raise CanonicalBacktestRejected(
                "canonical paper accounting currently assumes zero-yield idle cash; "
                "non-zero cash returns require an implemented cash-accrual ledger"
            )
        for name, value in (
            ("tax_estimate_source_ref", self.tax_estimate_source_ref),
            ("tax_policy_grade", self.tax_policy_grade),
            ("data_snapshot_id", self.data_snapshot_id),
            ("market_snapshot_id", self.market_snapshot_id),
            ("market_provenance_ref", self.market_provenance_ref),
            ("coverage_grade", self.coverage_grade),
            ("cash_return_label", self.cash_return_label),
            ("nifty_500_tri_source_ref", self.nifty_500_tri_source_ref),
            ("investable_universe_source_ref", self.investable_universe_source_ref),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if isinstance(self.delisted_security_count, bool) or not isinstance(self.delisted_security_count, int) or self.delisted_security_count < 0:
            raise ValueError("delisted_security_count must be a non-negative integer")
        for name, value in (
            ("nifty_500_tri_return", self.nifty_500_tri_return),
            ("investable_universe_return", self.investable_universe_return),
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= Decimal("-1"):
                raise ValueError(f"{name} must be a finite return greater than -100%")
        if not isinstance(self.quotes, tuple) or not self.quotes:
            raise ValueError("quotes must be a non-empty tuple")
        if not isinstance(self.forecasts, tuple) or not self.forecasts:
            raise ValueError("forecasts must be a non-empty tuple")

        quote_ids = set()
        for quote in self.quotes:
            if not isinstance(quote, PaperMarketQuote):
                raise TypeError("quotes must contain PaperMarketQuote values")
            if quote.timestamp > self.decision_at:
                raise CanonicalBacktestRejected(
                    f"quote for {quote.symbol} was not available by the decision cutoff"
                )
            if quote.average_daily_volume is None:
                raise CanonicalBacktestRejected(
                    f"ADV is required for capacity-aware backtests: {quote.symbol}"
                )
            if quote.security_id in quote_ids:
                raise ValueError("duplicate quote security IDs")
            quote_ids.add(quote.security_id)

        forecast_ids = set()
        for forecast in self.forecasts:
            if not isinstance(forecast, DistributionalForecast):
                raise TypeError("forecasts must contain DistributionalForecast values")
            if forecast.cutoff_at > self.return_panel.cutoff_at:
                raise CanonicalBacktestRejected("forecast is newer than the scenario-data cutoff")
            if forecast.instrument_id in forecast_ids:
                raise ValueError("duplicate forecast instrument IDs")
            forecast_ids.add(forecast.instrument_id)

        panel_ids = set(self.return_panel.instrument_ids)
        if quote_ids != panel_ids or forecast_ids != panel_ids:
            raise CanonicalBacktestRejected(
                "quotes, forecasts and PIT return panel must cover the same universe"
            )
        if not isinstance(self.sector_by_security, Mapping) or set(self.sector_by_security) != panel_ids:
            raise CanonicalBacktestRejected("sector map must cover the complete PIT universe")
        if not isinstance(self.tax_cost_rate_on_sales, Mapping):
            raise TypeError("tax_cost_rate_on_sales must be a mapping")
        if not set(self.tax_cost_rate_on_sales).issubset(panel_ids):
            raise ValueError("tax estimates contain securities outside the PIT universe")
        for security_id, rate in self.tax_cost_rate_on_sales.items():
            if not isinstance(security_id, UUID) or not isinstance(rate, Decimal) or not rate.is_finite() or not _ZERO <= rate <= _ONE:
                raise ValueError("tax estimates must map security UUIDs to rates in [0, 1]")
        if self.market_state_axes is not None:
            if not isinstance(self.market_state_axes, MarketStateAxes):
                raise TypeError("market_state_axes must be MarketStateAxes or None")
            if self.market_state_axes.as_of != self.decision_at.date():
                raise CanonicalBacktestRejected("market-state date does not match the decision session")
            if self.market_state_axes.knowledge_cutoff > self.return_panel.cutoff_at:
                raise CanonicalBacktestRejected("market-state data is newer than the PIT return panel")

        if not isinstance(self.discovery_signals, tuple) or any(
            not isinstance(signal, DiscoverySignal) for signal in self.discovery_signals
        ):
            raise TypeError("discovery_signals must be a tuple of DiscoverySignal values")
        routing_provenance = (
            self.aggregate_market_state_knowledge_cutoff,
            self.aggregate_market_state_source_ref,
            self.aggregate_market_state_source_sha256,
        )
        discovery_provenance = (
            self.discovery_source_ref,
            self.discovery_source_sha256,
        )
        if self.aggregate_market_state is None:
            if (
                self.discovery_signals
                or any(value is not None for value in routing_provenance)
                or any(value is not None for value in discovery_provenance)
            ):
                raise CanonicalBacktestRejected(
                    "strategy discovery signals/provenance require an aggregate market-state snapshot"
                )
        else:
            if not isinstance(self.aggregate_market_state, AggregateMarketState):
                raise TypeError("aggregate_market_state must be AggregateMarketState or None")
            if self.aggregate_market_state.as_of != self.decision_at.date():
                raise CanonicalBacktestRejected(
                    "aggregate market-state date does not match the strategy decision session"
                )
            state_cutoff = self.aggregate_market_state_knowledge_cutoff
            if (
                not isinstance(state_cutoff, datetime)
                or state_cutoff.tzinfo is None
                or state_cutoff.utcoffset() is None
            ):
                raise CanonicalBacktestRejected(
                    "aggregate market-state knowledge cutoff must be timezone-aware"
                )
            if state_cutoff > self.return_panel.cutoff_at or state_cutoff > self.decision_at:
                raise CanonicalBacktestRejected(
                    "aggregate market-state knowledge cutoff is newer than the PIT decision inputs"
                )
            if state_cutoff.date() != self.aggregate_market_state.as_of:
                raise CanonicalBacktestRejected(
                    "aggregate market-state knowledge cutoff must belong to its exact as_of session"
                )
            if not isinstance(self.aggregate_market_state_source_ref, str) or not self.aggregate_market_state_source_ref.strip():
                raise CanonicalBacktestRejected(
                    "aggregate market-state source reference is required for routed backtests"
                )
            source_digest = self.aggregate_market_state_source_sha256
            if (
                not isinstance(source_digest, str)
                or len(source_digest) != 64
                or any(character not in "0123456789abcdef" for character in source_digest)
            ):
                raise CanonicalBacktestRejected(
                    "aggregate market-state source SHA-256 must be lowercase hexadecimal"
                )
            if any(value is not None for value in discovery_provenance):
                discovery_ref, discovery_digest = discovery_provenance
                if not isinstance(discovery_ref, str) or not discovery_ref.strip():
                    raise CanonicalBacktestRejected(
                        "discovery source reference must be non-empty when discovery provenance is supplied"
                    )
                if (
                    not isinstance(discovery_digest, str)
                    or len(discovery_digest) != 64
                    or any(character not in "0123456789abcdef" for character in discovery_digest)
                ):
                    raise CanonicalBacktestRejected(
                        "discovery source SHA-256 must be lowercase hexadecimal"
                    )
            seen_signal_ids = set()
            seen_family_instruments = set()
            for signal in self.discovery_signals:
                if signal.signal_date != self.decision_at.date():
                    raise CanonicalBacktestRejected(
                        "discovery signals must be generated for the exact decision session"
                    )
                if signal.security_id not in panel_ids:
                    raise CanonicalBacktestRejected(
                        "discovery signal instrument is outside the PIT quote/forecast universe"
                    )
                if signal.signal_id in seen_signal_ids:
                    raise CanonicalBacktestRejected("duplicate discovery signal IDs in strategy routing input")
                family_instrument = (signal.family_name, signal.security_id)
                if family_instrument in seen_family_instruments:
                    raise CanonicalBacktestRejected(
                        "multiple same-family discovery signals for one instrument are ambiguous"
                    )
                seen_signal_ids.add(signal.signal_id)
                seen_family_instruments.add(family_instrument)

        object.__setattr__(self, "sector_by_security", dict(self.sector_by_security))
        object.__setattr__(self, "tax_cost_rate_on_sales", dict(self.tax_cost_rate_on_sales))

    @property
    def strategy_route(self):
        """Return the selected family route, or None for legacy un-routed sessions."""
        if self.aggregate_market_state is None:
            return None
        return route_for_market_state(
            self.aggregate_market_state,
            decision_date=self.decision_at.date(),
        )

    @property
    def strategy_entry_eligible_security_ids(self) -> Optional[Tuple[UUID, ...]]:
        """New-entry universe selected by the routed family.

        None preserves legacy sessions. An empty tuple is an explicit
        hold/observe-only decision and prevents all new entries.
        """
        route = self.strategy_route
        if route is None:
            return None
        if not route.allow_new_entries or route.family_name is None:
            return ()
        ids = {
            signal.security_id
            for signal in self.discovery_signals
            if signal.family_name == route.family_name
        }
        return tuple(sorted(ids, key=lambda item: item.hex))

    @property
    def strategy_route_manifest(self) -> Optional[dict[str, Any]]:
        """Stable, human-readable routing decision included in trial metadata."""
        route = self.strategy_route
        if route is None:
            return None
        selected_signals = tuple(
            signal for signal in self.discovery_signals
            if signal.family_name == route.family_name
        ) if route.family_name is not None else ()
        return {
            "router_version": STRATEGY_ROUTE_VERSION,
            "regime": self.aggregate_market_state.regime.value,
            "market_state_as_of": self.aggregate_market_state.as_of.isoformat(),
            "market_state_quality": self.aggregate_market_state.data_quality_flag,
            "market_state_security_count": self.aggregate_market_state.n_securities,
            "market_state_knowledge_cutoff": self.aggregate_market_state_knowledge_cutoff.isoformat(),
            "market_state_source_ref": self.aggregate_market_state_source_ref,
            "market_state_source_sha256": self.aggregate_market_state_source_sha256,
            "discovery_source_ref": self.discovery_source_ref,
            "discovery_source_sha256": self.discovery_source_sha256,
            "selected_strategy_family": route.family_name,
            "route_action": (
                "allocate" if route.allow_new_entries
                else ("observe_only" if route.family_name is not None else "hold_only")
            ),
            "allow_new_entries": route.allow_new_entries,
            "route_reason": route.reason,
            "discovery_signal_count": len(self.discovery_signals),
            "selected_family_signal_count": len(selected_signals),
            "entry_eligible_security_ids": [
                str(item) for item in self.strategy_entry_eligible_security_ids or ()
            ],
            "selected_signal_ids": [
                str(item.signal_id) for item in sorted(
                    selected_signals,
                    key=lambda item: (item.security_id.hex, item.signal_id.hex),
                )
            ],
        }

    def decision_input_hash(self) -> str:
        """Hash only information available to the model at decision time."""
        return _sha256({
            "decision_at": self.decision_at,
            "return_panel_hash": pit_panel_decision_hash(self.return_panel),
            "quotes": tuple(sorted(self.quotes, key=lambda item: item.security_id.hex)),
            "forecasts": tuple(
                _forecast_decision_payload(item)
                for item in sorted(self.forecasts, key=lambda item: item.instrument_id.hex)
            ),
            "sectors": self.sector_by_security,
            "tax_estimates": self.tax_cost_rate_on_sales,
            "market_state_axes": self.market_state_axes,
            "aggregate_market_state": self.aggregate_market_state,
            "discovery_signals": self.discovery_signals,
            "aggregate_market_state_knowledge_cutoff": self.aggregate_market_state_knowledge_cutoff,
            "aggregate_market_state_source_ref": self.aggregate_market_state_source_ref,
            "aggregate_market_state_source_sha256": self.aggregate_market_state_source_sha256,
            "discovery_source_ref": self.discovery_source_ref,
            "discovery_source_sha256": self.discovery_source_sha256,
            "strategy_route": self.strategy_route_manifest,
        })

    def evaluation_metadata_hash(self) -> str:
        """Hash evidence used to score a trial, separate from decision-time inputs."""
        return _sha256({
            "data_snapshot_id": self.data_snapshot_id,
            "market_snapshot_id": self.market_snapshot_id,
            "market_provenance_ref": self.market_provenance_ref,
            "coverage_grade": self.coverage_grade,
            "delisted_security_count": self.delisted_security_count,
            "cash_return_label": self.cash_return_label,
            "nifty_500_tri_return": self.nifty_500_tri_return,
            "nifty_500_tri_source_ref": self.nifty_500_tri_source_ref,
            "investable_universe_return": self.investable_universe_return,
            "investable_universe_source_ref": self.investable_universe_source_ref,
            "tax_policy_grade": self.tax_policy_grade,
            "tax_estimate_source_ref": self.tax_estimate_source_ref,
        })


@dataclass(frozen=True)
class BacktestPreRegistration:
    """Decision and kill criteria frozen before the first trial."""

    minimum_net_excess_return: Decimal
    maximum_drawdown: Decimal
    trial_budget: int
    kill_rule: str
    benchmark_id: str = "NIFTY_500_TRI"

    def __post_init__(self) -> None:
        if not isinstance(self.minimum_net_excess_return, Decimal) or not self.minimum_net_excess_return.is_finite() or self.minimum_net_excess_return <= Decimal("-1"):
            raise ValueError("minimum_net_excess_return must be a finite Decimal greater than -100%")
        if not isinstance(self.maximum_drawdown, Decimal) or not self.maximum_drawdown.is_finite() or not _ZERO <= self.maximum_drawdown <= _ONE:
            raise ValueError("maximum_drawdown must be in [0, 1]")
        if isinstance(self.trial_budget, bool) or not isinstance(self.trial_budget, int) or self.trial_budget < 1:
            raise ValueError("trial_budget must be a positive integer")
        if not isinstance(self.kill_rule, str) or len(self.kill_rule.strip()) < 20:
            raise ValueError("kill_rule must explicitly describe when the strategy is stopped")
        if self.benchmark_id != "NIFTY_500_TRI":
            raise ValueError("the canonical runner currently requires NIFTY_500_TRI")


@dataclass(frozen=True)
class CanonicalBacktestResult:
    initial_aum: Decimal
    final_nav: Decimal
    strategy_return: Decimal
    nifty_500_tri_return: Decimal
    investable_universe_return: Decimal
    net_excess_return: Decimal
    maximum_drawdown: Decimal
    sessions: int
    orders_submitted: int
    fills: int
    partial_fills: int
    pending_orders_at_end: int
    cost_multiplier: Decimal
    execution_journal_ref: str
    decision_hashes: Tuple[str, ...]
    data_snapshot_sha256: str
    coverage_grades: Tuple[str, ...]
    delisted_security_count: int
    delisted_security_counts: Tuple[int, ...]
    benchmark_source_refs: Tuple[str, ...]
    cash_return_labels: Tuple[str, ...]
    fee_schedule_grade: str
    tax_policy_grade: str
    tax_estimate_source_refs: Tuple[str, ...]
    tax_disclosure: str
    pre_registration_survived: bool
    promotion_eligible: bool = False
    return_basis: str = (
        "Marked NAV after executed paper fills and broker charges; excludes "
        "final statutory capital-gains-tax settlement and terminal liquidation costs."
    )

    @property
    def normalized_result_sha256(self) -> str:
        """Digest normalized metrics, excluding random event IDs and timestamps."""
        return _sha256({
            "initial_aum": self.initial_aum,
            "final_nav": self.final_nav,
            "strategy_return": self.strategy_return,
            "nifty_500_tri_return": self.nifty_500_tri_return,
            "investable_universe_return": self.investable_universe_return,
            "net_excess_return": self.net_excess_return,
            "maximum_drawdown": self.maximum_drawdown,
            "sessions": self.sessions,
            "orders_submitted": self.orders_submitted,
            "fills": self.fills,
            "partial_fills": self.partial_fills,
            "pending_orders_at_end": self.pending_orders_at_end,
            "cost_multiplier": self.cost_multiplier,
            "execution_journal_ref": self.execution_journal_ref,
            "decision_hashes": self.decision_hashes,
            "data_snapshot_sha256": self.data_snapshot_sha256,
            "coverage_grades": self.coverage_grades,
            "delisted_security_count": self.delisted_security_count,
            "delisted_security_counts": self.delisted_security_counts,
            "benchmark_source_refs": self.benchmark_source_refs,
            "cash_return_labels": self.cash_return_labels,
            "fee_schedule_grade": self.fee_schedule_grade,
            "tax_policy_grade": self.tax_policy_grade,
            "tax_estimate_source_refs": self.tax_estimate_source_refs,
            "pre_registration_survived": self.pre_registration_survived,
            "return_basis": self.return_basis,
        })


@dataclass(frozen=True)
class CanonicalBacktestFailure:
    initial_aum: Decimal
    cost_multiplier: Decimal
    error_type: str
    message: str


@dataclass(frozen=True)
class CanonicalBacktestGridReport:
    results: Tuple[CanonicalBacktestResult, ...]
    failures: Tuple[CanonicalBacktestFailure, ...]
    trial_count: int

    @property
    def capacity_frontier(self) -> Tuple[CanonicalBacktestResult, ...]:
        """Net return by AUM and cost band; compare only matching data coverage."""
        return self.results


class CanonicalEngineBacktester:
    """Run an AUM × cost grid through the same paper trading decision stack."""

    def __init__(
        self,
        *,
        trial_ledger: SQLiteTrialLedger,
        broker_config: Optional[PaperBrokerConfig] = None,
        bot_config: Optional[PaperBotConfig] = None,
        execution_journal_dir: Optional[str | Path] = None,
    ) -> None:
        if not isinstance(trial_ledger, SQLiteTrialLedger):
            raise TypeError("an append-only SQLiteTrialLedger is required")
        self.trial_ledger = trial_ledger
        self.broker_config = broker_config or PaperBrokerConfig()
        self.bot_config = bot_config or PaperBotConfig()
        self.execution_journal_dir = Path(
            execution_journal_dir or "artifacts/canonical_backtests/execution_journals"
        ).expanduser()
        if not str(self.execution_journal_dir).strip():
            raise ValueError("execution_journal_dir must be non-empty")
        self.execution_journal_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _scale_quote_spread(
        quote: PaperMarketQuote, multiplier: Decimal
    ) -> PaperMarketQuote:
        """Widen/narrow a two-sided quote around its mid for cost stress runs."""
        if not isinstance(quote, PaperMarketQuote):
            raise TypeError("quote must be a PaperMarketQuote")
        if not isinstance(multiplier, Decimal) or not multiplier.is_finite() or multiplier <= _ZERO:
            raise ValueError("spread multiplier must be a positive finite Decimal")
        midpoint = (quote.bid + quote.ask) / Decimal("2")
        half_spread = (quote.ask - quote.bid) * multiplier / Decimal("2")
        bid_raw = midpoint - half_spread
        ask_raw = midpoint + half_spread
        bid = max(
            quote.tick_size,
            (bid_raw / quote.tick_size).to_integral_value(rounding=ROUND_DOWN)
            * quote.tick_size,
        )
        ask = (
            (ask_raw / quote.tick_size).to_integral_value(rounding=ROUND_UP)
            * quote.tick_size
        )
        if ask < bid:
            ask = bid
        return replace(quote, bid=bid, ask=ask)

    def run_grid(
        self,
        sessions: Sequence[CanonicalBacktestSession],
        *,
        aum_levels: Sequence[Decimal],
        cost_multipliers: Sequence[Decimal],
        manifest: ExperimentManifest,
        pre_registration: BacktestPreRegistration,
    ) -> CanonicalBacktestGridReport:
        rows = tuple(sessions)
        if not rows or any(not isinstance(row, CanonicalBacktestSession) for row in rows):
            raise TypeError("sessions must be a non-empty sequence of CanonicalBacktestSession values")
        dates = tuple(row.decision_at.date() for row in rows)
        if any(right <= left for left, right in zip(dates, dates[1:])):
            raise CanonicalBacktestRejected("decision sessions must be strictly chronological")
        if not isinstance(manifest, ExperimentManifest):
            raise TypeError("manifest must be an ExperimentManifest")
        if not manifest.experiment_name.strip() or not manifest.code_version.strip():
            raise CanonicalBacktestRejected("experiment name and exact code version are required")
        if not isinstance(pre_registration, BacktestPreRegistration):
            raise TypeError("pre_registration must be BacktestPreRegistration")
        aums = tuple(aum_levels)
        multipliers = tuple(cost_multipliers)
        if len(aums) < 2:
            raise ValueError("capacity frontiers require at least two distinct AUM levels")
        if not multipliers:
            raise ValueError("at least one cost multiplier is required")
        required_cost_bands = {Decimal("1"), Decimal("2"), Decimal("3")}
        missing_cost_bands = required_cost_bands - set(multipliers)
        if missing_cost_bands:
            raise ValueError(
                "cost sensitivity must include 1x, 2x and 3x; missing "
                + ", ".join(sorted(str(value) for value in missing_cost_bands))
            )
        for value in aums:
            if not isinstance(value, Decimal) or not value.is_finite() or value <= _ZERO:
                raise ValueError("AUM levels must be positive finite Decimals")
        for value in multipliers:
            if not isinstance(value, Decimal) or not value.is_finite() or value <= _ZERO:
                raise ValueError("cost multipliers must be positive finite Decimals")
        if len(set(aums)) != len(aums) or len(set(multipliers)) != len(multipliers):
            raise ValueError("AUM levels and cost multipliers must be unique")
        combinations = [(aum, multiplier) for aum in aums for multiplier in multipliers]
        already_run = self.trial_ledger.total_trials()
        if already_run + len(combinations) > pre_registration.trial_budget:
            raise CanonicalBacktestRejected(
                f"trial budget exceeded: {already_run} existing + {len(combinations)} requested "
                f"> {pre_registration.trial_budget}"
            )

        snapshot_digest = _sha256({
            "decision_input_hashes": tuple(row.decision_input_hash() for row in rows),
            "evaluation_metadata_hashes": tuple(
                row.evaluation_metadata_hash() for row in rows
            ),
            "return_panel_decision_hashes": tuple(
                pit_panel_decision_hash(row.return_panel) for row in rows
            ),
        })
        results = []
        failures = []
        for aum, multiplier in combinations:
            trial_manifest = replace(
                manifest,
                manifest_id=uuid4(),
                data_snapshot_id=snapshot_digest,
                parameters={
                    **dict(manifest.parameters),
                    "pre_registration": {
                        "minimum_net_excess_return": str(pre_registration.minimum_net_excess_return),
                        "maximum_drawdown": str(pre_registration.maximum_drawdown),
                        "trial_budget": pre_registration.trial_budget,
                        "kill_rule": pre_registration.kill_rule,
                        "benchmark_id": pre_registration.benchmark_id,
                    },
                    "aum": str(aum),
                    "cost_multiplier": str(multiplier),
                    "session_count": len(rows),
                    "strategy_routing_version": (
                        STRATEGY_ROUTE_VERSION
                        if any(row.aggregate_market_state is not None for row in rows)
                        else None
                    ),
                    "strategy_routing_sessions": tuple(
                        row.strategy_route_manifest for row in rows
                    ),
                },
                cost_assumptions={
                    **dict(manifest.cost_assumptions),
                    "spread_multiplier": str(multiplier),
                    "slippage_multiplier": str(multiplier),
                    "impact_multiplier": str(multiplier),
                },
                execution_assumptions={
                    **dict(manifest.execution_assumptions),
                    "participation_rate": str(self.bot_config.max_participation_rate),
                    "broker_fee_schedule": (
                        self.broker_config.fee_schedule.schedule_id
                        if self.broker_config.fee_schedule is not None else "unverified_legacy_estimate"
                    ),
                },
                config_hash="",
            )
            trial_manifest.config_hash = trial_manifest.compute_hash()
            trial_id = self.trial_ledger.start_trial(
                trial_manifest,
                metadata={
                    "aum": str(aum),
                    "cost_multiplier": str(multiplier),
                    "benchmark": pre_registration.benchmark_id,
                },
            )
            engine = None
            try:
                scaled_broker = replace(
                    self.broker_config,
                    base_spread_bps=self.broker_config.base_spread_bps * multiplier,
                    base_slippage_bps=self.broker_config.base_slippage_bps * multiplier,
                    slippage_uncertainty_bps=(
                        self.broker_config.slippage_uncertainty_bps * multiplier
                    ),
                    impact_coefficient=self.broker_config.impact_coefficient * multiplier,
                )
                journal_path = self.execution_journal_dir / f"{trial_id}.sqlite3"
                engine = PaperTradingEngine(
                    initial_cash=aum,
                    broker_config=scaled_broker,
                    execution_journal_path=str(journal_path),
                )
                strict_bot_config = replace(self.bot_config, require_optimizer_capacity=True)
                bot = PaperTradingBot(engine, strict_bot_config)
                initial_nav = engine.portfolio.current_nav
                if not initial_nav.is_finite() or initial_nav <= _ZERO:
                    raise CanonicalBacktestRejected("opening NAV is unavailable or non-positive")

                nifty_growth = _ONE
                universe_growth = _ONE
                peak_nav = initial_nav
                max_drawdown = _ZERO
                decision_hashes = []
                order_count = 0
                fill_count = 0
                partial_fill_count = 0
                for session_index, session in enumerate(rows):
                    decision_hashes.append(session.decision_input_hash())
                    stress_quotes = tuple(
                        self._scale_quote_spread(quote, multiplier)
                        for quote in session.quotes
                    )
                    cycle = bot.run_cycle(
                        as_of=session.decision_at,
                        quotes=stress_quotes,
                        forecasts=session.forecasts,
                        return_panel=session.return_panel,
                        sector_by_security=session.sector_by_security,
                        tax_cost_rate_on_sales=session.tax_cost_rate_on_sales,
                        market_snapshot_id=session.market_snapshot_id,
                        market_provenance_ref=session.market_provenance_ref,
                        market_state_axes=session.market_state_axes,
                        entry_eligible_security_ids=(
                            session.strategy_entry_eligible_security_ids
                        ),
                    )
                    if cycle.settlement.trade_date != session.decision_at.date():
                        raise CanonicalBacktestRejected("paper settlement date differs from decision session")
                    # The first session establishes the starting mark. Its
                    # preceding return predates the strategy's first decision,
                    # so both benchmarks begin accruing from session two.
                    if session_index > 0:
                        nifty_growth *= _ONE + session.nifty_500_tri_return
                        universe_growth *= _ONE + session.investable_universe_return
                    marked_nav = engine.portfolio.current_nav
                    if not marked_nav.is_finite() or marked_nav <= _ZERO:
                        raise CanonicalBacktestRejected("portfolio NAV became unavailable or non-positive")
                    peak_nav = max(peak_nav, marked_nav)
                    drawdown = (peak_nav - marked_nav) / peak_nav if peak_nav > _ZERO else _ZERO
                    max_drawdown = max(max_drawdown, drawdown)
                    order_count += cycle.submitted_order_count
                    fill_count += cycle.settlement.orders_filled
                    partial_fill_count += cycle.settlement.fills_partial

                final_nav = engine.portfolio.current_nav
                strategy_return = final_nav / initial_nav - _ONE
                benchmark_return = nifty_growth - _ONE
                universe_return = universe_growth - _ONE
                excess_return = strategy_return - benchmark_return
                survived = (
                    excess_return >= pre_registration.minimum_net_excess_return
                    and max_drawdown <= pre_registration.maximum_drawdown
                )
                active_orders = engine.portfolio.order_manager.get_active_orders()
                fee_grade = (
                    self.broker_config.fee_schedule.grade.value
                    if self.broker_config.fee_schedule is not None
                    else "unverified_legacy_estimate"
                )
                tax_disclosure = (
                    "The optimizer used supplied per-security tax-on-sale estimates "
                    f"(policy grade: {', '.join(sorted({row.tax_policy_grade for row in rows}))}; "
                    f"evidence: {', '.join(sorted({row.tax_estimate_source_ref for row in rows}))}) "
                    "and the paper ledger tracked FIFO lots. This run is not a completed "
                    "statutory financial-year tax settlement; source-verified policy reconciliation remains required."
                )
                result = CanonicalBacktestResult(
                    initial_aum=aum,
                    final_nav=final_nav,
                    strategy_return=strategy_return,
                    nifty_500_tri_return=benchmark_return,
                    investable_universe_return=universe_return,
                    net_excess_return=excess_return,
                    maximum_drawdown=max_drawdown,
                    sessions=len(rows),
                    orders_submitted=order_count,
                    fills=fill_count,
                    partial_fills=partial_fill_count,
                    pending_orders_at_end=len(active_orders),
                    cost_multiplier=multiplier,
                    execution_journal_ref=str(journal_path),
                    decision_hashes=tuple(decision_hashes),
                    data_snapshot_sha256=snapshot_digest,
                    coverage_grades=tuple(row.coverage_grade for row in rows),
                    delisted_security_count=max(row.delisted_security_count for row in rows),
                    delisted_security_counts=tuple(row.delisted_security_count for row in rows),
                    benchmark_source_refs=tuple(sorted({
                        row.nifty_500_tri_source_ref for row in rows
                    } | {
                        row.investable_universe_source_ref for row in rows
                    })),
                    cash_return_labels=tuple(row.cash_return_label for row in rows),
                    fee_schedule_grade=fee_grade,
                    tax_policy_grade=";".join(sorted({row.tax_policy_grade for row in rows})),
                    tax_estimate_source_refs=tuple(sorted({row.tax_estimate_source_ref for row in rows})),
                    tax_disclosure=tax_disclosure,
                    pre_registration_survived=survived,
                    promotion_eligible=False,
                    return_basis=(
                        "Marked NAV after executed paper fills and broker charges; "
                        "excludes final statutory capital-gains-tax settlement and "
                        "terminal liquidation costs."
                    ),
                )
                self.trial_ledger.complete_trial(
                    trial_id,
                    results_summary={
                        "initial_aum": str(aum),
                        "final_nav": str(final_nav),
                        "strategy_return": str(strategy_return),
                        "nifty_500_tri_return": str(benchmark_return),
                        "investable_universe_return": str(universe_return),
                        "net_excess_return": str(excess_return),
                        "maximum_drawdown": str(max_drawdown),
                        "cost_multiplier": str(multiplier),
                        "execution_journal_ref": str(journal_path),
                        "data_snapshot_sha256": snapshot_digest,
                        "decision_hashes": list(decision_hashes),
                        "coverage_grades": list(result.coverage_grades),
                        "delisted_security_count": result.delisted_security_count,
                        "delisted_security_counts": list(result.delisted_security_counts),
                        "benchmark_source_refs": list(result.benchmark_source_refs),
                        "cash_return_labels": list(result.cash_return_labels),
                        "pre_registration_survived": survived,
                        "promotion_eligible": False,
                        "fee_schedule_grade": fee_grade,
                        "tax_policy_grade": result.tax_policy_grade,
                        "tax_estimate_source_refs": list(result.tax_estimate_source_refs),
                        "delisted_security_counts": list(result.delisted_security_counts),
                        "normalized_result_sha256": result.normalized_result_sha256,
                        "tax_disclosure": tax_disclosure,
                        "return_basis": result.return_basis,
                    },
                    conclusion="SURVIVED_PRE_REGISTERED_SCREEN_NOT_PROMOTED" if survived else "KILL_RULE_TRIGGERED",
                    passed_promotion_gate=False,
                    promotion_reason="Backtest screening is not an independent promotion decision.",
                )
                results.append(result)
            except Exception as exc:
                try:
                    self.trial_ledger.fail_trial(
                        trial_id,
                        error_type=type(exc).__name__,
                        message=str(exc)[:2000] or "unspecified backtest failure",
                    )
                except Exception:
                    pass
                failures.append(CanonicalBacktestFailure(
                    initial_aum=aum,
                    cost_multiplier=multiplier,
                    error_type=type(exc).__name__,
                    message=str(exc)[:2000] or "unspecified backtest failure",
                ))
            finally:
                if engine is not None:
                    engine.close()

        return CanonicalBacktestGridReport(
            results=tuple(results),
            failures=tuple(failures),
            trial_count=len(combinations),
        )


__all__ = [
    "BacktestPreRegistration",
    "CanonicalBacktestFailure",
    "CanonicalBacktestGridReport",
    "CanonicalBacktestResult",
    "CanonicalBacktestSession",
    "CanonicalBacktestRejected",
    "CanonicalEngineBacktester",
    "build_pit_return_panel",
    "pit_panel_decision_hash",
]
