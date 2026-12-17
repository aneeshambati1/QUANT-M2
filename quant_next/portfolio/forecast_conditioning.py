"""Forecast-conditioned joint terminal scenarios.

The input scenario set supplies the empirical cross-sectional copula (rank
dependence); each instrument's marginal is replaced with the corresponding
calibrated forecast quantile curve. Cash remains on the historical cash
marginal. This is a transparent rank-reordering approximation, not a fitted
multivariate distribution or a proof of calibration.

The unobserved 0th-percentile endpoint is inferred as 2 * ES05 - q05. Under a
linear quantile curve over [0, 5%], this makes the average lower-5% quantile
equal the supplied expected shortfall. This assumption is explicit and
testable; invalid implied support is rejected. Scenarios are terminal-only
because the current optimizer consumes terminal outcomes, not daily paths.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Mapping
from uuid import UUID, uuid5

from quant_next.discovery.forecast import DistributionalForecast
from quant_next.portfolio.scenario_optimizer import (
    JointReturnScenario,
    JointScenarioSet,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_EPSILON = Decimal("0.000000000000000001")
_NAMESPACE = UUID("41304f58-5f16-5d8c-9b89-0db64470d11a")
_VERSION = "rank-copula-forecast-conditioned-v1"


class ScenarioConditioningRejected(RuntimeError):
    """Raised when forecasts cannot safely condition the empirical joint set."""


def _linear_interpolate(
    probability: Decimal,
    nodes: tuple[tuple[Decimal, Decimal], ...],
) -> Decimal:
    if probability <= nodes[0][0]:
        return nodes[0][1]
    if probability >= nodes[-1][0]:
        return nodes[-1][1]
    for (left_p, left_q), (right_p, right_q) in zip(nodes, nodes[1:]):
        if left_p <= probability <= right_p:
            fraction = (probability - left_p) / (right_p - left_p)
            return left_q + fraction * (right_q - left_q)
    raise AssertionError("probability must lie inside the quantile node range")


def _forecast_nodes(forecast: DistributionalForecast, horizon_sessions: int):
    horizon = forecast.horizon(horizon_sessions)
    q05, q25, q50, q75, q95 = tuple(point.value for point in horizon.quantiles)
    implied_q00 = Decimal("2") * horizon.expected_shortfall_05 - q05
    if not implied_q00.is_finite() or implied_q00 <= Decimal("-1"):
        raise ScenarioConditioningRejected(
            f"forecast for {forecast.instrument_id} implies an invalid lower-tail support"
        )
    upper_slope = (q95 - q75) / Decimal("0.20")
    upper_endpoint = q95 + upper_slope * Decimal("0.05")
    nodes = (
        (Decimal("0"), implied_q00),
        (Decimal("0.05"), q05),
        (Decimal("0.25"), q25),
        (Decimal("0.50"), q50),
        (Decimal("0.75"), q75),
        (Decimal("0.95"), q95),
        (Decimal("1"), upper_endpoint),
    )
    if any(value <= Decimal("-1") for _, value in nodes):
        raise ScenarioConditioningRejected(
            f"forecast for {forecast.instrument_id} has a return quantile at or below -100%"
        )
    return nodes


def condition_joint_scenarios(
    scenarios: JointScenarioSet,
    forecasts: Mapping[UUID, DistributionalForecast],
    *,
    minimum_calibration_samples: int = 100,
    maximum_ood_score: Decimal = Decimal("0.20"),
) -> JointScenarioSet:
    """Replace historical marginals with forecast quantiles, preserving ranks.

    Forecasts must cover precisely the scenario universe and pass the existing
    fail-closed PIT/calibration/coverage gate. Each instrument is transformed
    monotonically by its weighted empirical mid-rank, preserving its ordering
    and therefore the empirical rank copula. Scenario probabilities and cash
    outcomes are unchanged.
    """
    if not isinstance(scenarios, JointScenarioSet):
        raise TypeError("scenarios must be a JointScenarioSet")
    if not isinstance(forecasts, Mapping) or not forecasts:
        raise TypeError("forecasts must be a non-empty mapping keyed by instrument UUID")
    if isinstance(minimum_calibration_samples, bool) or not isinstance(minimum_calibration_samples, int) or minimum_calibration_samples < 1:
        raise ValueError("minimum_calibration_samples must be a positive integer")
    if not isinstance(maximum_ood_score, Decimal) or not maximum_ood_score.is_finite() or not _ZERO <= maximum_ood_score <= _ONE:
        raise ValueError("maximum_ood_score must be a finite Decimal in [0, 1]")

    forecast_map = dict(forecasts)
    if any(not isinstance(key, UUID) for key in forecast_map):
        raise TypeError("forecast keys must be instrument UUIDs")
    if any(not isinstance(value, DistributionalForecast) for value in forecast_map.values()):
        raise TypeError("forecast values must be DistributionalForecast values")
    if any(key != value.instrument_id for key, value in forecast_map.items()):
        raise ScenarioConditioningRejected("forecast mapping keys must match forecast instrument IDs")

    scenario_ids = set(scenarios.scenarios[0].instrument_returns)
    if set(forecast_map) != scenario_ids:
        raise ScenarioConditioningRejected(
            "forecast coverage must match the joint scenario universe exactly"
        )

    nodes_by_id = {}
    fingerprint_rows = []
    for instrument_id in sorted(forecast_map, key=lambda item: item.hex):
        forecast = forecast_map[instrument_id]
        if forecast.cutoff_at > scenarios.cutoff_at:
            raise ScenarioConditioningRejected(
                f"forecast for {instrument_id} is newer than the joint scenario cutoff"
            )
        try:
            eligible, reason = forecast.allocation_eligibility(
                scenarios.horizon_sessions,
                minimum_calibration_samples=minimum_calibration_samples,
                maximum_ood_score=maximum_ood_score,
            )
            nodes = _forecast_nodes(forecast, scenarios.horizon_sessions)
        except (KeyError, ValueError) as exc:
            raise ScenarioConditioningRejected(
                f"forecast for {instrument_id} cannot condition the requested horizon: {exc}"
            ) from exc
        if not eligible:
            raise ScenarioConditioningRejected(
                f"forecast for {instrument_id} is not allocation eligible: {reason}"
            )
        nodes_by_id[instrument_id] = nodes
        fingerprint_rows.append({
            "instrument_id": str(instrument_id),
            "forecast_id": str(forecast.forecast_id),
            "snapshot_id": str(forecast.snapshot_id),
            "model_version": forecast.model_version,
            "horizon_sessions": scenarios.horizon_sessions,
            "quantiles": [format(point.value, "f") for point in forecast.horizon(scenarios.horizon_sessions).quantiles],
            "expected_shortfall_05": format(forecast.horizon(scenarios.horizon_sessions).expected_shortfall_05, "f"),
        })

    conditioned_returns = [dict() for _ in scenarios.scenarios]
    for instrument_id in sorted(forecast_map, key=lambda item: item.hex):
        ordered = sorted(
            range(len(scenarios.scenarios)),
            key=lambda index: (
                scenarios.scenarios[index].instrument_returns[instrument_id],
                scenarios.scenarios[index].scenario_id,
            ),
        )
        cumulative = _ZERO
        offset = 0
        while offset < len(ordered):
            historical_value = scenarios.scenarios[ordered[offset]].instrument_returns[instrument_id]
            tie_end = offset + 1
            while (
                tie_end < len(ordered)
                and scenarios.scenarios[ordered[tie_end]].instrument_returns[instrument_id]
                == historical_value
            ):
                tie_end += 1
            tied_indices = ordered[offset:tie_end]
            tied_probability = sum(
                (scenarios.scenarios[index].probability for index in tied_indices),
                _ZERO,
            )
            mid_rank = cumulative + tied_probability / Decimal("2")
            target_return = _linear_interpolate(mid_rank, nodes_by_id[instrument_id])
            if not target_return.is_finite() or target_return <= Decimal("-1"):
                raise ScenarioConditioningRejected(
                    f"conditioning produced an invalid return for {instrument_id}"
                )
            for scenario_index in tied_indices:
                conditioned_returns[scenario_index][instrument_id] = target_return
            cumulative += tied_probability
            offset = tie_end

    identity = {
        "version": _VERSION,
        "base_scenario_set_id": str(scenarios.scenario_set_id),
        "forecast_marginals": fingerprint_rows,
    }
    identity_text = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(identity_text.encode("utf-8")).hexdigest()
    conditioned = tuple(
        JointReturnScenario(
            scenario_id=f"{_VERSION}:{digest[:12]}:{index:06d}",
            probability=original.probability,
            cash_return=original.cash_return,
            instrument_returns=conditioned_returns[index],
        )
        for index, original in enumerate(scenarios.scenarios)
    )
    return JointScenarioSet(
        scenario_set_id=uuid5(_NAMESPACE, digest),
        cutoff_at=scenarios.cutoff_at,
        horizon_sessions=scenarios.horizon_sessions,
        generator_version=_VERSION,
        provenance_ref=(
            f"{scenarios.provenance_ref}#forecast-marginals-sha256={digest}"
            "#terminal-only=true"
        ),
        scenarios=conditioned,
    )


__all__ = ["ScenarioConditioningRejected", "condition_joint_scenarios"]
