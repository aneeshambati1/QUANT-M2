"""Scenario-based shared-capital portfolio optimization for research and paper simulation.

Consumes calibrated point-in-time forecasts plus an externally generated,
aligned joint-return scenario set. It does not generate forecasts or scenarios,
submit orders, or bypass the independent risk authority.

The optimizer jointly considers incumbents, challengers and cash. It maximizes
expected log terminal wealth less a CVaR penalty, after supplied turnover costs,
tax-on-sale estimates and capital-occupation drag. Missing or stale evidence
fails closed.

Forecasts currently gate eligibility and supply horizon/cost metadata; the
objective is driven by the supplied joint scenarios and does not itself
transform forecast quantiles or expected shortfall into scenario marginals.
The scenario distribution must therefore be forecast-conditioned upstream
before this can be treated as a forecast-driven portfolio engine. The current
moving-block-bootstrap generator is a historical-scenario baseline.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Dict, Mapping, Optional, Tuple
from uuid import UUID

from quant_next.discovery.forecast import DistributionalForecast
from quant_next.execution.cost_model import ExecutionCostModel


_ZERO = Decimal("0")
_EPSILON = Decimal("0.0000000001")


def _require_decimal(name: str, value: Decimal, *, minimum=None, maximum=None, strict_minimum=False):
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if minimum is not None:
        if value <= minimum if strict_minimum else value < minimum:
            qualifier = "greater than" if strict_minimum else "at least"
            raise ValueError(f"{name} must be {qualifier} {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be at most {maximum}")


def _compound_returns(values: Tuple[Decimal, ...]) -> Decimal:
    growth = Decimal("1")
    for value in values:
        growth *= Decimal("1") + value
    return growth - Decimal("1")


class ScenarioOptimizationRejected(RuntimeError):
    """Raised when forecast, scenario or portfolio inputs fail closed."""


@dataclass(frozen=True)
class JointReturnScenario:
    """One aligned scenario across cash and stable PIT instrument IDs."""

    scenario_id: str
    probability: Decimal
    cash_return: Decimal
    instrument_returns: Mapping[UUID, Decimal]
    # Optional aligned per-session path payload. The current objective and
    # feasibility checks use terminal scenarios only; paths are schema-checked
    # for a future explicit path-risk module and are not a current risk control.
    path_cash_returns: Tuple[Decimal, ...] = ()
    path_instrument_returns: Tuple[Mapping[UUID, Decimal], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.scenario_id, str) or not self.scenario_id.strip():
            raise ValueError("scenario_id is required")
        if not isinstance(self.instrument_returns, Mapping):
            raise TypeError("instrument_returns must be a mapping")
        if (
            not isinstance(self.probability, Decimal)
            or not self.probability.is_finite()
            or self.probability <= 0
        ):
            raise ValueError("scenario probability must be a positive finite Decimal")
        if (
            not isinstance(self.cash_return, Decimal)
            or not self.cash_return.is_finite()
            or self.cash_return <= Decimal("-1")
        ):
            raise ValueError("cash return must be a finite Decimal greater than -100%")
        returns = dict(self.instrument_returns)
        # Empty instrument returns are valid for an explicit cash-only scenario.
        for instrument_id, value in returns.items():
            if not isinstance(instrument_id, UUID):
                raise TypeError("scenario return keys must be instrument UUIDs")
            if (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or value <= Decimal("-1")
            ):
                raise ValueError(
                    "instrument returns must be finite Decimals greater than -100%"
                )
        object.__setattr__(self, "instrument_returns", MappingProxyType(returns))

        if not isinstance(self.path_cash_returns, tuple):
            raise TypeError("path_cash_returns must be a tuple")
        if not isinstance(self.path_instrument_returns, tuple):
            raise TypeError("path_instrument_returns must be a tuple")
        cash_path = self.path_cash_returns
        instrument_rows = []
        for index, row in enumerate(self.path_instrument_returns):
            if not isinstance(row, Mapping):
                raise TypeError(f"path_instrument_returns[{index}] must be a mapping")
            instrument_rows.append(MappingProxyType(dict(row)))
        instrument_path = tuple(instrument_rows)
        if bool(cash_path) != bool(instrument_path):
            raise ValueError("cash and instrument paths must be supplied together")
        if len(cash_path) != len(instrument_path):
            raise ValueError("cash and instrument path lengths must match")
        for cash_value, asset_row in zip(cash_path, instrument_path):
            if (
                not isinstance(cash_value, Decimal)
                or not cash_value.is_finite()
                or cash_value <= Decimal("-1")
            ):
                raise ValueError("path cash returns must be finite and greater than -100%")
            if set(asset_row) != set(returns):
                raise ValueError("every path row must cover the same instruments as terminal returns")
            for value in asset_row.values():
                if (
                    not isinstance(value, Decimal)
                    or not value.is_finite()
                    or value <= Decimal("-1")
                ):
                    raise ValueError(
                        "path instrument returns must be finite and greater than -100%"
                    )

        if cash_path:
            cash_terminal = _compound_returns(cash_path)
            if abs(cash_terminal - self.cash_return) > _EPSILON:
                raise ValueError("cash path does not compound to terminal cash return")
            for instrument_id, terminal_return in returns.items():
                path_terminal = _compound_returns(
                    tuple(row[instrument_id] for row in instrument_path)
                )
                if abs(path_terminal - terminal_return) > _EPSILON:
                    raise ValueError(
                        f"path does not compound to terminal return for {instrument_id}"
                    )
        object.__setattr__(self, "path_cash_returns", cash_path)
        object.__setattr__(self, "path_instrument_returns", instrument_path)


@dataclass(frozen=True)
class JointScenarioSet:
    """Versioned, point-in-time joint return distribution for one horizon."""

    scenario_set_id: UUID
    cutoff_at: datetime
    horizon_sessions: int
    generator_version: str
    provenance_ref: str
    scenarios: Tuple[JointReturnScenario, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.scenario_set_id, UUID):
            raise TypeError("scenario_set_id must be a UUID")
        if (
            not isinstance(self.cutoff_at, datetime)
            or self.cutoff_at.tzinfo is None
            or self.cutoff_at.utcoffset() is None
        ):
            raise ValueError("scenario cutoff_at must be a timezone-aware datetime")
        if isinstance(self.horizon_sessions, bool) or not isinstance(self.horizon_sessions, int) or self.horizon_sessions <= 0:
            raise ValueError("scenario horizon_sessions must be a positive integer")
        if not isinstance(self.generator_version, str) or not self.generator_version.strip():
            raise ValueError("scenario generator_version is required")
        if not isinstance(self.provenance_ref, str) or not self.provenance_ref.strip():
            raise ValueError("scenario provenance_ref is required")
        if not isinstance(self.scenarios, tuple) or not self.scenarios:
            raise ValueError("scenarios must be a non-empty tuple")
        if any(not isinstance(scenario, JointReturnScenario) for scenario in self.scenarios):
            raise TypeError("scenarios must contain JointReturnScenario values")
        ids = [scenario.scenario_id for scenario in self.scenarios]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate scenario IDs are not allowed")
        instrument_coverage = set(self.scenarios[0].instrument_returns)
        path_presence = bool(self.scenarios[0].path_cash_returns)
        for scenario in self.scenarios:
            if set(scenario.instrument_returns) != instrument_coverage:
                raise ValueError(
                    "every scenario must cover exactly the same instrument set"
                )
            if bool(scenario.path_cash_returns) != path_presence:
                raise ValueError(
                    "scenario paths must be present on every scenario or none"
                )
            if path_presence and len(scenario.path_cash_returns) != self.horizon_sessions:
                raise ValueError(
                    "scenario path length must equal horizon_sessions"
                )
        probability_sum = sum((item.probability for item in self.scenarios), _ZERO)
        if abs(probability_sum - Decimal("1")) > _EPSILON:
            raise ValueError("scenario probabilities must sum to one")


@dataclass(frozen=True)
class PortfolioCandidate:
    """An incumbent or challenger represented by a calibrated forecast."""

    forecast: DistributionalForecast
    sector: str
    current_weight: Decimal = Decimal("0")
    max_weight: Decimal = Decimal("1")
    tax_cost_rate_on_sales: Optional[Decimal] = None
    annual_occupation_drag_rate: Decimal = Decimal("0")
    reference_price: Optional[Decimal] = None
    average_daily_volume: Optional[Decimal] = None
    volatility: Optional[Decimal] = None
    observed_spread_bps: Optional[Decimal] = None

    def __post_init__(self) -> None:
        if not isinstance(self.forecast, DistributionalForecast):
            raise TypeError("forecast must be a DistributionalForecast")
        if not isinstance(self.sector, str) or not self.sector.strip():
            raise ValueError("sector is required; use an explicit UNKNOWN label if needed")
        _require_decimal("current_weight", self.current_weight, minimum=Decimal("0"), maximum=Decimal("1"))
        _require_decimal("max_weight", self.max_weight, minimum=Decimal("0"), maximum=Decimal("1"), strict_minimum=True)
        if self.tax_cost_rate_on_sales is None:
            if self.current_weight > _ZERO:
                raise ValueError(
                    "an explicit tax-on-sale estimate is required for every incumbent holding"
                )
            object.__setattr__(self, "tax_cost_rate_on_sales", _ZERO)
        else:
            _require_decimal(
                "tax_cost_rate_on_sales",
                self.tax_cost_rate_on_sales,
                minimum=Decimal("0"),
                maximum=Decimal("1"),
            )
        _require_decimal("annual_occupation_drag_rate", self.annual_occupation_drag_rate, minimum=Decimal("0"), maximum=Decimal("1"))
        for name, value, strict in (
            ("reference_price", self.reference_price, True),
            ("average_daily_volume", self.average_daily_volume, True),
            ("volatility", self.volatility, False),
            ("observed_spread_bps", self.observed_spread_bps, False),
        ):
            if value is not None:
                _require_decimal(name, value, minimum=_ZERO, strict_minimum=strict)
        liquidity_values = (self.reference_price, self.average_daily_volume, self.volatility, self.observed_spread_bps)
        if self.average_daily_volume is not None and any(
            value is None for value in (
                self.reference_price, self.volatility, self.observed_spread_bps
            )
        ):
            raise ValueError("ADV requires matching price, volatility and spread inputs")
        object.__setattr__(self, "sector", self.sector.strip())

    @property
    def instrument_id(self) -> UUID:
        return self.forecast.instrument_id


@dataclass(frozen=True)
class ScenarioAllocation:
    instrument_id: UUID
    sector: str
    current_weight: Decimal
    target_weight: Decimal
    action: str
    reason: str


@dataclass(frozen=True)
class ScenarioOptimizationResult:
    decision_cutoff: datetime
    scenario_set_id: UUID
    horizon_sessions: int
    allocations: Tuple[ScenarioAllocation, ...]
    cash_weight: Decimal
    expected_terminal_wealth: Decimal
    expected_log_wealth: Decimal
    cvar_loss: Decimal
    objective_value: Decimal
    turnover_weight: Decimal
    transaction_cost_weight: Decimal
    estimated_tax_cost_weight: Decimal
    occupation_drag_weight: Decimal
    iterations: int


@dataclass(frozen=True)
class ScenarioStabilityRun:
    initial_weights: Tuple[Decimal, ...]
    target_weights: Tuple[Decimal, ...]
    objective_value: Decimal
    result: ScenarioOptimizationResult


@dataclass(frozen=True)
class ScenarioStabilityAssessment:
    stable: bool
    run_count: int
    maximum_objective_spread: Decimal
    maximum_target_weight_deviation: Decimal
    objective_values: Tuple[Decimal, ...]
    runs: Tuple[ScenarioStabilityRun, ...]
    note: str = (
        "Multi-start sensitivity diagnostic only; it does not prove global optimality "
        "or validate forecast/scenario quality."
    )


class ScenarioPortfolioOptimizer:
    """Deterministic long-only joint optimizer using supplied scenarios.

    The paper bot supplies calibrated PIT forecasts, forecast-conditioned
    joint scenarios, current holdings and independent risk-derived limits.
    Liquidity inputs are optional for legacy research calls; strict callers
    can require ADV, price, volatility and spread evidence for every candidate.
    """

    def __init__(
        self,
        *,
        min_cash_reserve: Decimal = Decimal("0.05"),
        max_sector_weight: Optional[Decimal] = None,
        max_position_weight: Optional[Decimal] = None,
        max_positions: Optional[int] = None,
        risk_aversion: Decimal = Decimal("1.0"),
        cvar_level: Decimal = Decimal("0.05"),
        minimum_calibration_samples: int = 100,
        maximum_ood_score: Decimal = Decimal("0.20"),
        execution_cost_model: Optional[ExecutionCostModel] = None,
        require_capacity_inputs: bool = False,
        step_sizes: Tuple[Decimal, ...] = (
            Decimal("0.10"), Decimal("0.05"), Decimal("0.02"),
            Decimal("0.01"), Decimal("0.0025"),
        ),
        iterations_per_step: int = 2,
    ) -> None:
        _require_decimal("min_cash_reserve", min_cash_reserve, minimum=Decimal("0"), maximum=Decimal("1"))
        if min_cash_reserve == Decimal("1"):
            raise ValueError("min_cash_reserve must be in [0, 1)")
        if max_sector_weight is not None:
            _require_decimal("max_sector_weight", max_sector_weight, minimum=Decimal("0"), maximum=Decimal("1"), strict_minimum=True)
        if max_position_weight is not None:
            _require_decimal("max_position_weight", max_position_weight, minimum=Decimal("0"), maximum=Decimal("1"), strict_minimum=True)
        if max_positions is not None and (
            isinstance(max_positions, bool)
            or not isinstance(max_positions, int)
            or max_positions < 1
        ):
            raise ValueError("max_positions must be None or a positive integer")
        _require_decimal("risk_aversion", risk_aversion, minimum=Decimal("0"))
        _require_decimal("cvar_level", cvar_level, minimum=Decimal("0"), maximum=Decimal("1"), strict_minimum=True)
        if isinstance(minimum_calibration_samples, bool) or not isinstance(minimum_calibration_samples, int) or minimum_calibration_samples < 1:
            raise ValueError("minimum_calibration_samples must be a positive integer")
        _require_decimal("maximum_ood_score", maximum_ood_score, minimum=Decimal("0"), maximum=Decimal("1"))
        if not isinstance(step_sizes, tuple) or not step_sizes:
            raise ValueError("step_sizes must be a non-empty tuple")
        for step in step_sizes:
            _require_decimal("step_size", step, minimum=Decimal("0"), strict_minimum=True)
        if tuple(sorted(step_sizes, reverse=True)) != step_sizes:
            raise ValueError("step_sizes must be sorted largest-to-smallest")
        if isinstance(iterations_per_step, bool) or not isinstance(iterations_per_step, int) or iterations_per_step < 1:
            raise ValueError("iterations_per_step must be a positive integer")
        if execution_cost_model is not None and not isinstance(execution_cost_model, ExecutionCostModel):
            raise TypeError("execution_cost_model must be ExecutionCostModel or None")
        if not isinstance(require_capacity_inputs, bool):
            raise TypeError("require_capacity_inputs must be a boolean")
        if require_capacity_inputs and (
            execution_cost_model is None
            or execution_cost_model.max_participation_rate is None
        ):
            raise ValueError(
                "strict capacity checks require an ExecutionCostModel with an explicit participation cap"
            )

        self.min_cash_reserve = min_cash_reserve
        self.max_sector_weight = max_sector_weight
        self.max_position_weight = max_position_weight
        self.max_positions = max_positions
        self.risk_aversion = risk_aversion
        self.cvar_level = cvar_level
        self.minimum_calibration_samples = minimum_calibration_samples
        self.maximum_ood_score = maximum_ood_score
        self.execution_cost_model = execution_cost_model
        self.require_capacity_inputs = require_capacity_inputs
        self.step_sizes = step_sizes
        self.iterations_per_step = iterations_per_step

    def optimize(
        self,
        candidates: Tuple[PortfolioCandidate, ...],
        scenarios: JointScenarioSet,
        *,
        initial_weights: Optional[Tuple[Decimal, ...]] = None,
        portfolio_value: Optional[Decimal] = None,
    ) -> ScenarioOptimizationResult:
        """Optimize all candidates and incumbents together against cash."""
        if not isinstance(scenarios, JointScenarioSet):
            raise TypeError("scenarios must be a JointScenarioSet")
        if not isinstance(candidates, (tuple, list)):
            raise TypeError("candidates must be a tuple or list of PortfolioCandidate values")
        if any(not isinstance(item, PortfolioCandidate) for item in candidates):
            raise TypeError("candidates must contain PortfolioCandidate values")
        items = tuple(sorted(candidates, key=lambda item: item.instrument_id.hex))
        if len({item.instrument_id for item in items}) != len(items):
            raise ValueError("duplicate instrument IDs in portfolio candidates")
        if portfolio_value is not None:
            _require_decimal("portfolio_value", portfolio_value, minimum=_ZERO, strict_minimum=True)
        if self.require_capacity_inputs:
            if portfolio_value is None:
                raise ScenarioOptimizationRejected("portfolio value is required for optimizer capacity checks")
            missing_liquidity = [
                str(item.instrument_id) for item in items
                if item.reference_price is None or item.average_daily_volume is None
                or item.volatility is None or item.observed_spread_bps is None
            ]
            if missing_liquidity:
                raise ScenarioOptimizationRejected("ADV/price/volatility/spread inputs are missing for " + ", ".join(missing_liquidity[:10]))

        required_ids = {item.instrument_id for item in items}
        for candidate in items:
            forecast = candidate.forecast
            if forecast.cutoff_at > scenarios.cutoff_at:
                raise ScenarioOptimizationRejected(
                    f"forecast for {candidate.instrument_id} is newer than scenario cutoff"
                )
            try:
                forecast.horizon(scenarios.horizon_sessions)
            except KeyError as exc:
                raise ScenarioOptimizationRejected(
                    f"forecast for {candidate.instrument_id} lacks the scenario horizon"
                ) from exc
            eligible, reason = forecast.allocation_eligibility(
                scenarios.horizon_sessions,
                minimum_calibration_samples=self.minimum_calibration_samples,
                maximum_ood_score=self.maximum_ood_score,
            )
            if not eligible:
                raise ScenarioOptimizationRejected(
                    f"forecast for {candidate.instrument_id} is not allocation eligible: {reason}"
                )

        for scenario in scenarios.scenarios:
            missing = required_ids - set(scenario.instrument_returns)
            if missing:
                raise ScenarioOptimizationRejected(
                    f"scenario {scenario.scenario_id} is missing returns for {len(missing)} candidates"
                )

        if initial_weights is None:
            weights = self._initial_weights(items)
        else:
            if not isinstance(initial_weights, tuple) or len(initial_weights) != len(items):
                raise ValueError("initial_weights must be a tuple matching sorted candidate count")
            weights = list(initial_weights)
            if any(
                not isinstance(value, Decimal)
                or not value.is_finite()
                or value < _ZERO
                or value > Decimal("1")
                for value in weights
            ):
                raise ValueError("initial_weights must contain finite Decimals in [0, 1]")
            if not self._is_feasible(items, weights, portfolio_value):
                raise ScenarioOptimizationRejected("supplied optimizer starting weights are infeasible")
        metrics = self._evaluate(items, scenarios, weights, portfolio_value)
        if metrics is None:
            raise ScenarioOptimizationRejected(
                "initial feasible portfolio has non-positive terminal wealth in a scenario"
            )

        iterations = 0
        joint_indices = self._joint_search_indices(items, scenarios)
        for step in self.step_sizes:
            for iteration in range(self.iterations_per_step):
                # Single-coordinate search is fast, but can get trapped at the
                # all-cash local optimum when diversification is only valuable
                # after two imperfectly correlated assets enter together. Run a
                # bounded paired-coordinate pass before the single-name pass.
                if iteration == 0 and len(joint_indices) > 1:
                    for left_pos, left_index in enumerate(joint_indices):
                        for right_index in joint_indices[left_pos + 1:]:
                            left = items[left_index]
                            right = items[right_index]
                            current_left, current_right = weights[left_index], weights[right_index]
                            best_pair = (current_left, current_right)
                            best_metrics = metrics
                            left_options = {
                                max(_ZERO, current_left - step),
                                min(
                                    left.max_weight,
                                    self.max_position_weight if self.max_position_weight is not None else Decimal("1"),
                                    current_left + step,
                                ),
                            }
                            right_options = {
                                max(_ZERO, current_right - step),
                                min(
                                    right.max_weight,
                                    self.max_position_weight if self.max_position_weight is not None else Decimal("1"),
                                    current_right + step,
                                ),
                            }
                            for proposed_left in sorted(left_options):
                                for proposed_right in sorted(right_options):
                                    if proposed_left == current_left and proposed_right == current_right:
                                        continue
                                    trial = list(weights)
                                    trial[left_index] = proposed_left
                                    trial[right_index] = proposed_right
                                    if not self._is_feasible(items, trial, portfolio_value):
                                        continue
                                    trial_metrics = self._evaluate(items, scenarios, trial, portfolio_value)
                                    if trial_metrics is not None and (
                                        trial_metrics["objective"]
                                        > best_metrics["objective"] + Decimal("0.000000000001")
                                    ):
                                        best_pair = (proposed_left, proposed_right)
                                        best_metrics = trial_metrics
                            if best_pair != (current_left, current_right):
                                weights[left_index], weights[right_index] = best_pair
                                metrics = best_metrics
                for index, candidate in enumerate(items):
                    iterations += 1
                    current = weights[index]
                    best_weight = current
                    best_metrics = metrics
                    options = {
                        current,
                        max(_ZERO, current - step),
                        min(
                            candidate.max_weight,
                            self.max_position_weight if self.max_position_weight is not None else Decimal("1"),
                            current + step,
                        ),
                    }
                    for proposed in sorted(options):
                        if proposed == current:
                            continue
                        trial = list(weights)
                        trial[index] = proposed
                        if not self._is_feasible(items, trial, portfolio_value):
                            continue
                        trial_metrics = self._evaluate(items, scenarios, trial, portfolio_value)
                        if trial_metrics is not None and (
                            trial_metrics["objective"]
                            > best_metrics["objective"] + Decimal("0.000000000001")
                        ):
                            best_weight = proposed
                            best_metrics = trial_metrics
                    if best_weight != current:
                        weights[index] = best_weight
                        metrics = best_metrics

        allocations = []
        for candidate, target in zip(items, weights):
            current = candidate.current_weight
            if abs(target - current) <= _EPSILON:
                action, reason = "HOLD", "target unchanged by joint optimization"
            elif target > current:
                action = "ADD" if current > 0 else "BUY"
                reason = "positive marginal contribution under joint scenario objective"
            elif target == 0:
                action = "EXIT"
                reason = "cash improves risk-adjusted terminal wealth after switching costs"
            else:
                action = "TRIM"
                reason = "lower target improves risk-adjusted terminal wealth after costs"
            allocations.append(ScenarioAllocation(
                instrument_id=candidate.instrument_id,
                sector=candidate.sector,
                current_weight=current,
                target_weight=target,
                action=action,
                reason=reason,
            ))

        return ScenarioOptimizationResult(
            decision_cutoff=scenarios.cutoff_at,
            scenario_set_id=scenarios.scenario_set_id,
            horizon_sessions=scenarios.horizon_sessions,
            allocations=tuple(allocations),
            cash_weight=Decimal("1") - sum(weights, _ZERO),
            expected_terminal_wealth=metrics["expected_terminal_wealth"],
            expected_log_wealth=metrics["expected_log_wealth"],
            cvar_loss=metrics["cvar_loss"],
            objective_value=metrics["objective"],
            turnover_weight=metrics["turnover_weight"],
            transaction_cost_weight=metrics["transaction_cost_weight"],
            estimated_tax_cost_weight=metrics["estimated_tax_cost_weight"],
            occupation_drag_weight=metrics["occupation_drag_weight"],
            iterations=iterations,
        )

    def assess_stability(
        self,
        candidates: Tuple[PortfolioCandidate, ...],
        scenarios: JointScenarioSet,
        *,
        maximum_objective_spread: Decimal = Decimal("0.0025"),
        maximum_target_weight_deviation: Decimal = Decimal("0.05"),
        portfolio_value: Optional[Decimal] = None,
    ) -> ScenarioStabilityAssessment:
        """Run deterministic multi-start optimization and report path sensitivity.

        Starts include the normal allocator initialization, all-cash,
        the incumbent book when feasible, and a feasible equal-weight seed.
        This is a diagnostic, not a global-optimality certificate.
        """
        _require_decimal(
            "maximum_objective_spread",
            maximum_objective_spread,
            minimum=_ZERO,
        )
        _require_decimal(
            "maximum_target_weight_deviation",
            maximum_target_weight_deviation,
            minimum=_ZERO,
            maximum=Decimal("1"),
        )
        if not isinstance(candidates, (tuple, list)):
            raise TypeError("candidates must be a tuple or list of PortfolioCandidate values")
        items = tuple(sorted(candidates, key=lambda item: item.instrument_id.hex))
        if any(not isinstance(item, PortfolioCandidate) for item in items):
            raise TypeError("candidates must contain PortfolioCandidate values")
        if self.require_capacity_inputs and portfolio_value is None:
            raise ScenarioOptimizationRejected("portfolio value is required for capacity-aware stability assessment")
        if not items:
            result = self.optimize((), scenarios, portfolio_value=portfolio_value)
            run = ScenarioStabilityRun((), (), result.objective_value, result)
            return ScenarioStabilityAssessment(
                stable=True,
                run_count=1,
                maximum_objective_spread=_ZERO,
                maximum_target_weight_deviation=_ZERO,
                objective_values=(result.objective_value,),
                runs=(run,),
            )
        starts: list[Tuple[Decimal, ...]] = [
            tuple(self._initial_weights(items)),
            tuple(_ZERO for _ in items),
        ]
        incumbent = tuple(item.current_weight for item in items)
        if self._is_feasible(items, list(incumbent), portfolio_value):
            starts.append(incumbent)

        equal_count = len(items) if self.max_positions is None else min(len(items), self.max_positions)
        selected = tuple(range(equal_count))
        low, high = _ZERO, Decimal("1")
        for _ in range(64):
            mid = (low + high) / Decimal("2")
            trial = [_ZERO for _ in items]
            for index in selected:
                trial[index] = mid
            if self._is_feasible(items, trial, portfolio_value):
                low = mid
            else:
                high = mid
        equal_seed = [_ZERO for _ in items]
        for index in selected:
            equal_seed[index] = low
        if self._is_feasible(items, equal_seed, portfolio_value):
            starts.append(tuple(equal_seed))

        unique_starts: list[Tuple[Decimal, ...]] = []
        for start in starts:
            if start not in unique_starts:
                unique_starts.append(start)

        runs: list[ScenarioStabilityRun] = []
        for start in unique_starts:
            result = self.optimize(items, scenarios, initial_weights=start, portfolio_value=portfolio_value)
            targets = tuple(row.target_weight for row in result.allocations)
            runs.append(ScenarioStabilityRun(
                initial_weights=start,
                target_weights=targets,
                objective_value=result.objective_value,
                result=result,
            ))
        objective_values = tuple(row.objective_value for row in runs)
        objective_spread = max(objective_values) - min(objective_values)
        maximum_deviation = _ZERO
        for index, left in enumerate(runs):
            for right in runs[index + 1:]:
                deviation = max(
                    (abs(a - b) for a, b in zip(left.target_weights, right.target_weights)),
                    default=_ZERO,
                )
                maximum_deviation = max(maximum_deviation, deviation)
        return ScenarioStabilityAssessment(
            stable=(
                objective_spread <= maximum_objective_spread
                and maximum_deviation <= maximum_target_weight_deviation
            ),
            run_count=len(runs),
            maximum_objective_spread=objective_spread,
            maximum_target_weight_deviation=maximum_deviation,
            objective_values=objective_values,
            runs=tuple(runs),
        )

    def _joint_search_indices(
        self,
        candidates: Tuple[PortfolioCandidate, ...],
        scenarios: JointScenarioSet,
        challenger_limit: int = 32,
    ) -> list[int]:
        """Bound paired search to incumbents plus promising challengers.

        All existing positions are retained in the paired search. New entries
        are screened by scenario-expected return net of forecast trading cost
        and duration drag, then capped to avoid quadratic work over a large
        exchange universe.
        """
        incumbents = [
            index for index, candidate in enumerate(candidates)
            if candidate.current_weight > _EPSILON
        ]
        challengers = []
        for index, candidate in enumerate(candidates):
            if candidate.current_weight > _EPSILON:
                continue
            expected_return = sum(
                scenario.probability * scenario.instrument_returns[candidate.instrument_id]
                for scenario in scenarios.scenarios
            )
            duration = candidate.forecast.horizon(
                scenarios.horizon_sessions
            ).duration.expected_sessions
            drag = (
                candidate.forecast.estimated_round_trip_cost
                + candidate.annual_occupation_drag_rate * duration / Decimal("252")
            )
            challengers.append((expected_return - drag, str(candidate.instrument_id), index))
        challengers.sort(key=lambda item: (-item[0], item[1]))
        chosen = incumbents + [item[2] for item in challengers[:challenger_limit]]
        return sorted(set(chosen), key=lambda index: str(candidates[index].instrument_id))

    def _initial_weights(self, candidates: Tuple[PortfolioCandidate, ...]) -> list[Decimal]:
        weights = [
            min(
                item.current_weight,
                item.max_weight,
                self.max_position_weight if self.max_position_weight is not None else Decimal("1"),
            )
            for item in candidates
        ]
        active = [index for index, weight in enumerate(weights) if weight > 0]
        if self.max_positions is not None and len(active) > self.max_positions:
            keep = set(sorted(
                active,
                key=lambda index: (-weights[index], str(candidates[index].instrument_id)),
            )[:self.max_positions])
            weights = [weight if index in keep else _ZERO for index, weight in enumerate(weights)]

        if self.max_sector_weight is not None:
            sector_totals: Dict[str, Decimal] = {}
            for candidate, weight in zip(candidates, weights):
                sector_totals[candidate.sector] = sector_totals.get(candidate.sector, _ZERO) + weight
            for sector, total in sector_totals.items():
                if total > self.max_sector_weight:
                    factor = self.max_sector_weight / total
                    weights = [
                        weight * factor if candidate.sector == sector else weight
                        for candidate, weight in zip(candidates, weights)
                    ]

        invested = sum(weights, _ZERO)
        maximum_invested = Decimal("1") - self.min_cash_reserve
        if invested > maximum_invested:
            factor = maximum_invested / invested
            weights = [weight * factor for weight in weights]
        return weights

    def _is_feasible(
        self,
        candidates: Tuple[PortfolioCandidate, ...],
        weights: list[Decimal],
        portfolio_value: Optional[Decimal] = None,
    ) -> bool:
        if len(weights) != len(candidates):
            return False
        if any(
            weight < 0
            or weight > min(
                candidate.max_weight,
                self.max_position_weight if self.max_position_weight is not None else Decimal("1"),
            )
            for candidate, weight in zip(candidates, weights)
        ):
            return False
        if self.execution_cost_model is not None and portfolio_value is not None:
            for candidate, target in zip(candidates, weights):
                change = abs(target - candidate.current_weight)
                if change <= _EPSILON:
                    continue
                if candidate.average_daily_volume is None or candidate.reference_price is None:
                    if self.require_capacity_inputs:
                        return False
                    continue
                capacity = self.execution_cost_model.max_order_quantity(candidate.average_daily_volume)
                if capacity is not None:
                    quantity = change * portfolio_value / candidate.reference_price
                    if quantity > capacity + _EPSILON:
                        return False
        if sum(weights, _ZERO) > Decimal("1") - self.min_cash_reserve + _EPSILON:
            return False
        if (
            self.max_positions is not None
            and sum(1 for weight in weights if weight > _EPSILON) > self.max_positions
        ):
            return False
        if self.max_sector_weight is not None:
            sectors: Dict[str, Decimal] = {}
            for candidate, weight in zip(candidates, weights):
                sectors[candidate.sector] = sectors.get(candidate.sector, _ZERO) + weight
            if any(total > self.max_sector_weight + _EPSILON for total in sectors.values()):
                return False
        return True

    def _evaluate(
        self,
        candidates: Tuple[PortfolioCandidate, ...],
        scenarios: JointScenarioSet,
        weights: list[Decimal],
        portfolio_value: Optional[Decimal] = None,
    ) -> Optional[Dict[str, Decimal]]:
        cash_weight = Decimal("1") - sum(weights, _ZERO)
        transaction_cost = _ZERO
        tax_cost = _ZERO
        occupation_drag = _ZERO
        turnover = _ZERO
        for candidate, target in zip(candidates, weights):
            change = abs(target - candidate.current_weight)
            sold = max(_ZERO, candidate.current_weight - target)
            duration = candidate.forecast.horizon(scenarios.horizon_sessions).duration.expected_sessions
            cost_rate = candidate.forecast.estimated_round_trip_cost
            if (
                self.execution_cost_model is not None and portfolio_value is not None
                and candidate.reference_price is not None and candidate.average_daily_volume is not None
                and candidate.volatility is not None and candidate.observed_spread_bps is not None
                and change > _ZERO
            ):
                quantity = change * portfolio_value / candidate.reference_price
                estimate = self.execution_cost_model.estimate_cost(
                    quantity=quantity, reference_price=candidate.reference_price,
                    volume=candidate.average_daily_volume, volatility=candidate.volatility,
                    observed_spread_bps=candidate.observed_spread_bps,
                )
                cost_rate = max(cost_rate, estimate.cost_rate * Decimal("2"))
            transaction_cost += change * cost_rate
            tax_cost += sold * candidate.tax_cost_rate_on_sales
            occupation_drag += (
                target * candidate.annual_occupation_drag_rate
                * duration / Decimal("252")
            )
            turnover += change

        wealths = []
        expected_log = _ZERO
        expected_terminal = _ZERO
        for scenario in scenarios.scenarios:
            wealth = cash_weight * (Decimal("1") + scenario.cash_return)
            for candidate, weight in zip(candidates, weights):
                wealth += weight * (
                    Decimal("1") + scenario.instrument_returns[candidate.instrument_id]
                )
            wealth -= transaction_cost + tax_cost + occupation_drag
            if wealth <= 0:
                return None
            wealths.append((Decimal("1") - wealth, scenario.probability))
            expected_terminal += scenario.probability * wealth
            expected_log += scenario.probability * wealth.ln()

        tail_remaining = self.cvar_level
        tail_sum = _ZERO
        for loss, probability in sorted(wealths, key=lambda item: item[0], reverse=True):
            included = min(probability, tail_remaining)
            tail_sum += loss * included
            tail_remaining -= included
            if tail_remaining <= 0:
                break
        if tail_remaining > _EPSILON:
            return None
        cvar_loss = max(_ZERO, tail_sum / self.cvar_level)
        expected_log_decimal = expected_log
        objective = expected_log_decimal - self.risk_aversion * cvar_loss
        return {
            "expected_terminal_wealth": expected_terminal,
            "expected_log_wealth": expected_log_decimal,
            "cvar_loss": cvar_loss,
            "objective": objective,
            "turnover_weight": turnover,
            "transaction_cost_weight": transaction_cost,
            "estimated_tax_cost_weight": tax_cost,
            "occupation_drag_weight": occupation_drag,
        }
