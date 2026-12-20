"""Selection-bias diagnostics for quantitative research.

Implements the Probabilistic/Deflated Sharpe Ratio and combinatorially
symmetric cross-validation (CSCV) Probability of Backtest Overfitting.

These are research diagnostics, not a substitute for chronological holdouts,
purging/embargo, dependence-aware inference, or a prospective paper record.
All strategy returns supplied to CSCV must use the same dates and units.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from math import comb, exp, isfinite, log, sqrt
from statistics import NormalDist
from typing import Sequence


_EULER_MASCHERONI = 0.5772156649015329
_NORMAL = NormalDist()


def _finite_number(name: str, value: float) -> float:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a finite real number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError(f"{name} must be a finite real number") from exc
    if not isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def probabilistic_sharpe_ratio(
    observed_sharpe: float,
    benchmark_sharpe: float,
    sample_count: int,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
) -> float:
    """Probability that the true per-period Sharpe exceeds a benchmark.

    Sharpe and benchmark Sharpe must be in the same per-observation units.
    Kurtosis is Pearson (non-excess) kurtosis, so Gaussian returns use 3.
    Skewness and kurtosis should be measured from the same sample.
    """
    observed = _finite_number("observed_sharpe", observed_sharpe)
    benchmark = _finite_number("benchmark_sharpe", benchmark_sharpe)
    skew = _finite_number("skewness", skewness)
    kurt = _finite_number("kurtosis", kurtosis)
    if isinstance(sample_count, bool) or not isinstance(sample_count, int) or sample_count < 2:
        raise ValueError("sample_count must be an integer of at least 2")
    if kurt < 0:
        raise ValueError("Pearson kurtosis cannot be negative")

    variance_term = (
        1.0
        - skew * observed
        + ((kurt - 1.0) / 4.0) * observed * observed
    )
    if not isfinite(variance_term) or variance_term <= 0:
        raise ValueError("Sharpe estimation variance term must be positive and finite")
    statistic = (observed - benchmark) * sqrt(sample_count - 1) / sqrt(variance_term)
    return min(1.0, max(0.0, _NORMAL.cdf(statistic)))


@dataclass(frozen=True)
class DeflatedSharpeResult:
    observed_sharpe: float
    expected_max_sharpe: float
    probability: float
    trial_count: int
    sample_count: int
    trial_sharpe_mean: float
    trial_sharpe_std: float


def deflated_sharpe_ratio(
    observed_sharpe: float,
    trial_sharpes: Sequence[float],
    sample_count: int,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
) -> DeflatedSharpeResult:
    """Estimate the probability observed Sharpe exceeds the expected best null.

    The expected maximum uses a normal-order-statistic approximation for the
    maximum of trial_count Gaussian trial-Sharpe estimates. Trial dependence
    is not removed by this approximation; correlated strategies make the
    effective independent trial count uncertain. Report that limitation.
    """
    observed = _finite_number("observed_sharpe", observed_sharpe)
    values = tuple(_finite_number("trial_sharpe", item) for item in trial_sharpes)
    if len(values) < 2:
        raise ValueError("at least two trial Sharpe values are required")
    if isinstance(sample_count, bool) or not isinstance(sample_count, int) or sample_count < 2:
        raise ValueError("sample_count must be an integer of at least 2")

    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    std = sqrt(variance)
    n_trials = len(values)
    z1 = _NORMAL.inv_cdf(1.0 - 1.0 / n_trials)
    z2 = _NORMAL.inv_cdf(1.0 - 1.0 / (n_trials * exp(1.0)))
    expected_max = mean + std * (
        (1.0 - _EULER_MASCHERONI) * z1
        + _EULER_MASCHERONI * z2
    )
    probability = probabilistic_sharpe_ratio(
        observed, expected_max, sample_count, skewness, kurtosis
    )
    return DeflatedSharpeResult(
        observed_sharpe=observed,
        expected_max_sharpe=expected_max,
        probability=probability,
        trial_count=n_trials,
        sample_count=sample_count,
        trial_sharpe_mean=mean,
        trial_sharpe_std=std,
    )


@dataclass(frozen=True)
class PBOResult:
    probability_of_backtest_overfitting: float
    split_count: int
    fold_count: int
    strategy_count: int
    logits: tuple[float, ...]
    selected_in_sample_strategies: tuple[int, ...]
    selected_out_of_sample_percentiles: tuple[float, ...]


def _sharpe(values: Sequence[float], risk_free_rate: float) -> float:
    if len(values) < 2:
        raise ValueError("each partition needs at least 2 observations")
    excess = [value - risk_free_rate for value in values]
    mean = sum(excess) / len(excess)
    variance = sum((value - mean) ** 2 for value in excess) / (len(excess) - 1)
    if variance <= 0 or not isfinite(variance):
        raise ValueError("CSCV cannot rank a zero-variance strategy partition")
    return mean / sqrt(variance)


def combinatorially_symmetric_cross_validation(
    strategy_returns: Sequence[Sequence[float]],
    *,
    fold_count: int = 8,
    risk_free_rate_per_period: float = 0.0,
    maximum_splits: int = 100_000,
) -> PBOResult:
    """Estimate PBO by selecting in-sample winners and ranking them OOS.

    Input is a rectangular T x N matrix: rows are equally spaced observations
    and columns are candidate strategies. T is partitioned into an even number
    of contiguous folds. Every combination of half the folds is in-sample;
    the complement is out-of-sample. The best in-sample Sharpe strategy is
    ranked among all strategies OOS.

    OOS percentile is the selected strategy mid-rank from worst (near 0) to
    best (near 1), scaled by N+1. PBO is the fraction of splits with logit <= 0.
    CSCV measures selection instability; it is not a chronological forward
    test and must not replace walk-forward or sealed holdout evaluation.
    """
    if isinstance(fold_count, bool) or not isinstance(fold_count, int) or fold_count < 4 or fold_count % 2:
        raise ValueError("fold_count must be an even integer of at least 4")
    if isinstance(maximum_splits, bool) or not isinstance(maximum_splits, int) or maximum_splits < 1:
        raise ValueError("maximum_splits must be a positive integer")
    risk_free = _finite_number("risk_free_rate_per_period", risk_free_rate_per_period)

    rows = tuple(tuple(_finite_number("strategy return", item) for item in row) for row in strategy_returns)
    if not rows:
        raise ValueError("strategy_returns cannot be empty")
    observation_count = len(rows)
    strategy_count = len(rows[0])
    if strategy_count < 2:
        raise ValueError("at least two strategies are required")
    if any(len(row) != strategy_count for row in rows):
        raise ValueError("strategy_returns must be a rectangular T x N matrix")
    if observation_count < fold_count * 2:
        raise ValueError("at least two observations per fold are required")

    split_count = comb(fold_count, fold_count // 2)
    if split_count > maximum_splits:
        raise ValueError(
            f"CSCV requires {split_count} splits, exceeding maximum_splits={maximum_splits}"
        )

    folds: list[tuple[int, ...]] = []
    for fold_index in range(fold_count):
        start = (fold_index * observation_count) // fold_count
        end = ((fold_index + 1) * observation_count) // fold_count
        indices = tuple(range(start, end))
        if len(indices) < 2:
            raise ValueError("each CSCV fold must contain at least two observations")
        folds.append(indices)

    logits: list[float] = []
    selected: list[int] = []
    percentiles: list[float] = []
    all_fold_ids = set(range(fold_count))
    for in_sample_fold_ids in combinations(range(fold_count), fold_count // 2):
        in_sample_ids = set(in_sample_fold_ids)
        out_sample_fold_ids = sorted(all_fold_ids - in_sample_ids)
        in_sample_indices = [
            index for fold_id in in_sample_fold_ids for index in folds[fold_id]
        ]
        out_sample_indices = [
            index for fold_id in out_sample_fold_ids for index in folds[fold_id]
        ]

        in_sample_scores = []
        out_sample_scores = []
        for strategy_index in range(strategy_count):
            in_values = [rows[index][strategy_index] for index in in_sample_indices]
            out_values = [rows[index][strategy_index] for index in out_sample_indices]
            in_sample_scores.append(_sharpe(in_values, risk_free))
            out_sample_scores.append(_sharpe(out_values, risk_free))

        winner = max(range(strategy_count), key=in_sample_scores.__getitem__)
        winner_score = out_sample_scores[winner]
        tolerance = 1e-12
        lower = sum(score < winner_score - tolerance for score in out_sample_scores)
        equal = sum(abs(score - winner_score) <= tolerance for score in out_sample_scores)
        midrank = lower + (equal + 1.0) / 2.0
        omega = midrank / (strategy_count + 1.0)
        logit = log(omega / (1.0 - omega))
        selected.append(winner)
        percentiles.append(omega)
        logits.append(logit)

    pbo = sum(value <= 0.0 for value in logits) / len(logits)
    return PBOResult(
        probability_of_backtest_overfitting=pbo,
        split_count=len(logits),
        fold_count=fold_count,
        strategy_count=strategy_count,
        logits=tuple(logits),
        selected_in_sample_strategies=tuple(selected),
        selected_out_of_sample_percentiles=tuple(percentiles),
    )
