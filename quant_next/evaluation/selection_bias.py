"""Selection-bias diagnostics for research promotion gates.

Inputs must be point-in-time, out-of-sample returns or block-level strategy
scores. These functions do not repair leakage, survivorship bias, or invalid
experiment histories.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from math import comb, erf, exp, log, sqrt
from statistics import NormalDist
from typing import Iterable

import numpy as np


_EULER_MASCHERONI = 0.5772156649015329
_NORMAL = NormalDist()


@dataclass(frozen=True)
class DeflatedSharpeResult:
    observations: int
    trials: int
    sharpe_per_period: float
    annualized_sharpe: float
    benchmark_sharpe_per_period: float
    expected_max_sharpe_per_period: float
    deflated_threshold_sharpe_per_period: float
    probability_sharpe_exceeds_benchmark: float


@dataclass(frozen=True)
class PBOResult:
    blocks: int
    strategies: int
    combinations: int
    probability_overfit: float
    median_oos_rank_fraction: float
    logits: tuple[float, ...]
    selected_strategy_indices: tuple[int, ...]


def _finite_1d(values: Iterable[float], name: str) -> np.ndarray:
    try:
        array = np.asarray(values, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a one-dimensional numeric sequence") from exc
    if array.ndim != 1 or array.size == 0:
        raise ValueError(f"{name} must be a non-empty one-dimensional sequence")
    if not np.isfinite(array).all():
        raise ValueError(f"{name} must contain only finite values")
    return array


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + erf(value / sqrt(2.0)))


def deflated_sharpe_ratio(
    returns: Iterable[float],
    *,
    trials: int,
    benchmark_sharpe: float = 0.0,
    periods_per_year: int = 252,
) -> DeflatedSharpeResult:
    """Compute a Deflated Sharpe probability from per-period excess returns.

    trials is the number of strategy/parameter trials represented by the
    research search. It must not be omitted or set to one merely to improve
    the result. The annualized Sharpe is descriptive; the probability is
    computed on the unannualized per-period Sharpe.
    """
    sample = _finite_1d(returns, "returns")
    if sample.size < 3:
        raise ValueError("at least three return observations are required")
    if isinstance(trials, bool) or not isinstance(trials, int) or trials < 1:
        raise ValueError("trials must be a positive integer")
    if (
        isinstance(periods_per_year, bool)
        or not isinstance(periods_per_year, int)
        or periods_per_year < 1
    ):
        raise ValueError("periods_per_year must be a positive integer")
    try:
        benchmark = float(benchmark_sharpe)
    except (TypeError, ValueError) as exc:
        raise ValueError("benchmark_sharpe must be finite") from exc
    if not np.isfinite(benchmark):
        raise ValueError("benchmark_sharpe must be finite")

    mean = float(np.mean(sample))
    std = float(np.std(sample, ddof=1))
    if std <= 0.0 or not np.isfinite(std):
        raise ValueError("returns must have positive finite sample volatility")
    sharpe = mean / std

    centered = sample - mean
    population_variance = float(np.mean(centered ** 2))
    if population_variance <= 0.0:
        raise ValueError("returns must have positive variance")
    skew = float(np.mean(centered ** 3) / population_variance ** 1.5)
    pearson_kurtosis = float(np.mean(centered ** 4) / population_variance ** 2)

    # Moment adjustment used in the probabilistic/deflated Sharpe framework.
    variance_adjustment = (
        1.0 - skew * sharpe
        + ((pearson_kurtosis - 1.0) / 4.0) * sharpe ** 2
    )
    if not np.isfinite(variance_adjustment) or variance_adjustment <= 0.0:
        raise ValueError("return moments do not yield a valid Sharpe sampling variance")

    sharpe_sampling_std = sqrt(variance_adjustment / sample.size)
    if trials == 1:
        expected_max_z = 0.0
    else:
        p1 = 1.0 - 1.0 / trials
        p2 = 1.0 - 1.0 / (trials * exp(1.0))
        expected_max_z = (
            (1.0 - _EULER_MASCHERONI) * _NORMAL.inv_cdf(p1)
            + _EULER_MASCHERONI * _NORMAL.inv_cdf(p2)
        )
    expected_max = expected_max_z * sharpe_sampling_std
    threshold = benchmark + expected_max

    z_score = (
        (sharpe - threshold)
        * sqrt(sample.size - 1)
        / sqrt(variance_adjustment)
    )
    probability = min(1.0, max(0.0, _normal_cdf(z_score)))

    return DeflatedSharpeResult(
        observations=int(sample.size),
        trials=trials,
        sharpe_per_period=sharpe,
        annualized_sharpe=sharpe * sqrt(periods_per_year),
        benchmark_sharpe_per_period=benchmark,
        expected_max_sharpe_per_period=expected_max,
        deflated_threshold_sharpe_per_period=threshold,
        probability_sharpe_exceeds_benchmark=probability,
    )


def probability_of_backtest_overfitting(
    block_scores: Iterable[Iterable[float]],
    *,
    max_combinations: int = 10_000,
) -> PBOResult:
    """Estimate PBO using combinatorially symmetric cross-validation.

    Input shape is (even number of contiguous time blocks, candidate strategies).
    Each cell is the same performance score computed for that strategy on that
    block. Half the blocks form IS and the complementary half form OOS. The
    IS winner's OOS rank is converted to a logit.

    This routine cannot validate that blocks are genuinely contiguous,
    non-overlapping, equally constructed, or free from look-ahead. The caller
    must construct the matrix using frozen experiments and point-in-time data.
    """
    try:
        matrix = np.asarray(block_scores, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("block_scores must be a numeric two-dimensional matrix") from exc
    if matrix.ndim != 2:
        raise ValueError("block_scores must be a two-dimensional matrix")
    blocks, strategies = matrix.shape
    if blocks < 4 or blocks % 2:
        raise ValueError("PBO requires an even number of at least four time blocks")
    if strategies < 2:
        raise ValueError("PBO requires at least two candidate strategies")
    if not np.isfinite(matrix).all():
        raise ValueError("block_scores must contain only finite values")
    if (
        isinstance(max_combinations, bool)
        or not isinstance(max_combinations, int)
        or max_combinations < 1
    ):
        raise ValueError("max_combinations must be a positive integer")

    combination_count = comb(blocks, blocks // 2)
    if combination_count > max_combinations:
        raise ValueError(
            f"PBO requires {combination_count} combinations, above limit {max_combinations}"
        )

    logits: list[float] = []
    selected: list[int] = []
    rank_fractions: list[float] = []
    all_indices = set(range(blocks))

    for in_sample_tuple in combinations(range(blocks), blocks // 2):
        in_sample = np.fromiter(in_sample_tuple, dtype=int)
        out_sample = np.fromiter(sorted(all_indices - set(in_sample_tuple)), dtype=int)
        in_scores = np.mean(matrix[in_sample, :], axis=0)
        oos_scores = np.mean(matrix[out_sample, :], axis=0)
        winner = int(np.argmax(in_scores))
        winner_oos = float(oos_scores[winner])

        less = int(np.sum(oos_scores < winner_oos))
        equal = int(np.sum(oos_scores == winner_oos))
        average_ascending_rank = less + (equal + 1.0) / 2.0
        omega = average_ascending_rank / (strategies + 1.0)
        logit = log(omega / (1.0 - omega))

        logits.append(logit)
        selected.append(winner)
        rank_fractions.append(omega)

    values = np.asarray(logits, dtype=float)
    return PBOResult(
        blocks=blocks,
        strategies=strategies,
        combinations=combination_count,
        probability_overfit=float(np.mean(values < 0.0)),
        median_oos_rank_fraction=float(np.median(rank_fractions)),
        logits=tuple(logits),
        selected_strategy_indices=tuple(selected),
    )
