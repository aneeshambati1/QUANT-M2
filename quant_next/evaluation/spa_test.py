"""Hansen Superior Predictive Ability test with stationary bootstrap.

The input matrix must contain aligned, per-period benchmark-relative returns:
rows are the same chronological observations and columns are candidate
strategies. This is a research diagnostic, not a substitute for chronological
walk-forward validation, a sealed holdout, or a prospective paper record.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import floor, log, sqrt
from typing import Iterable

import numpy as np


@dataclass(frozen=True)
class SPATestResult:
    observations: int
    strategies: int
    bootstrap_samples: int
    block_length: int
    hac_lag: int
    statistic: float
    p_value: float
    critical_value_90: float
    critical_value_95: float
    critical_value_99: float
    selected_strategy_index: int
    recentering_method: str


def _validated_matrix(values: Iterable[Iterable[float]]) -> np.ndarray:
    try:
        matrix = np.asarray(values, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("performance_differentials must be a numeric 2D matrix") from exc
    if matrix.ndim != 2 or matrix.shape[0] < 30 or matrix.shape[1] < 1:
        raise ValueError("performance_differentials must have at least 30 rows and one strategy column")
    if not np.isfinite(matrix).all():
        raise ValueError("performance_differentials must contain only finite values")
    return matrix


def _hac_long_run_variance(matrix: np.ndarray, lag: int) -> np.ndarray:
    centered = matrix - np.mean(matrix, axis=0, keepdims=True)
    n = matrix.shape[0]
    variance = np.sum(centered * centered, axis=0) / n
    for offset in range(1, lag + 1):
        weight = 1.0 - offset / (lag + 1.0)
        covariance = np.sum(
            centered[offset:] * centered[:-offset], axis=0
        ) / n
        variance += 2.0 * weight * covariance
    return variance


def _stationary_bootstrap_indices(
    n: int,
    block_length: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """Circular stationary-bootstrap indices with geometric block lengths."""
    restart_probability = 1.0 / block_length
    indices = np.empty(n, dtype=np.int64)
    indices[0] = rng.integers(0, n)
    restarts = rng.random(n - 1) < restart_probability
    fresh = rng.integers(0, n, size=n - 1)
    for position in range(1, n):
        if restarts[position - 1]:
            indices[position] = fresh[position - 1]
        else:
            indices[position] = (indices[position - 1] + 1) % n
    return indices


def hansen_spa_test(
    performance_differentials: Iterable[Iterable[float]],
    *,
    bootstrap_samples: int = 999,
    block_length: int | None = None,
    hac_lag: int | None = None,
    seed: int = 0,
) -> SPATestResult:
    """Test whether any candidate has positive mean performance vs benchmark.

    Uses Newey-West Bartlett long-run variance estimates for studentization,
    stationary-bootstrap resampling shared across strategies, and Hansen's
    consistent recentering rule. The input is already differential return
    (strategy minus benchmark) per period; no annualization is performed.

    The p-value is a finite-bootstrap estimate with the plus-one correction.
    Trial families and strategy definitions must be frozen before evaluation.
    """
    matrix = _validated_matrix(performance_differentials)
    n, strategy_count = matrix.shape
    if (
        isinstance(bootstrap_samples, bool)
        or not isinstance(bootstrap_samples, int)
        or bootstrap_samples < 99
    ):
        raise ValueError("bootstrap_samples must be an integer of at least 99")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a non-negative integer")

    if block_length is None:
        block_length = max(2, int(round(n ** (1.0 / 3.0))))
    if (
        isinstance(block_length, bool)
        or not isinstance(block_length, int)
        or not 2 <= block_length <= n
    ):
        raise ValueError("block_length must be an integer in [2, observations]")

    if hac_lag is None:
        hac_lag = max(1, int(floor(4.0 * (n / 100.0) ** (2.0 / 9.0))))
    if (
        isinstance(hac_lag, bool)
        or not isinstance(hac_lag, int)
        or not 0 <= hac_lag < n
    ):
        raise ValueError("hac_lag must be an integer in [0, observations)")

    means = np.mean(matrix, axis=0)
    lrv = _hac_long_run_variance(matrix, hac_lag)
    if not np.isfinite(lrv).all() or np.any(lrv <= 0.0):
        raise ValueError("each strategy must have positive finite HAC long-run variance")

    standard_errors = np.sqrt(lrv / n)
    t_statistics = np.sqrt(n) * means / np.sqrt(lrv)
    selected_index = int(np.argmax(t_statistics))
    observed_statistic = max(0.0, float(t_statistics[selected_index]))

    # Consistent SPA recentering: retain clearly negative means; set other
    # means to zero under the least-favourable null.
    threshold_multiplier = sqrt(2.0 * log(max(log(n), 1.0000000001)))
    recenter_threshold = -threshold_multiplier * standard_errors
    recentered_means = np.where(means < recenter_threshold, means, 0.0)
    null_centered = matrix - means.reshape(1, -1) + recentered_means.reshape(1, -1)

    rng = np.random.default_rng(seed)
    bootstrap_statistics = np.empty(bootstrap_samples, dtype=float)
    for sample_index in range(bootstrap_samples):
        indices = _stationary_bootstrap_indices(n, block_length, rng)
        sample_means = np.mean(null_centered[indices, :], axis=0)
        sample_t = np.sqrt(n) * sample_means / np.sqrt(lrv)
        bootstrap_statistics[sample_index] = max(0.0, float(np.max(sample_t)))

    exceedances = int(np.sum(bootstrap_statistics >= observed_statistic))
    p_value = (exceedances + 1.0) / (bootstrap_samples + 1.0)
    critical = np.quantile(bootstrap_statistics, [0.90, 0.95, 0.99])

    return SPATestResult(
        observations=n,
        strategies=strategy_count,
        bootstrap_samples=bootstrap_samples,
        block_length=block_length,
        hac_lag=hac_lag,
        statistic=observed_statistic,
        p_value=float(p_value),
        critical_value_90=float(critical[0]),
        critical_value_95=float(critical[1]),
        critical_value_99=float(critical[2]),
        selected_strategy_index=selected_index,
        recentering_method="hansen_consistent_recentring",
    )
