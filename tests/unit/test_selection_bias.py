"""Tests for Deflated Sharpe Ratio and CSCV PBO diagnostics."""
import math
import random

import pytest

from quant_next.evaluation.selection_bias import (
    combinatorially_symmetric_cross_validation,
    deflated_sharpe_ratio,
    probabilistic_sharpe_ratio,
)


def test_probabilistic_sharpe_is_bounded_and_increases_with_observed_edge():
    weak = probabilistic_sharpe_ratio(0.1, 0.0, 252, 0.0, 3.0)
    strong = probabilistic_sharpe_ratio(0.8, 0.0, 252, 0.0, 3.0)
    assert 0.0 <= weak <= 1.0
    assert 0.0 <= strong <= 1.0
    assert strong > weak


def test_deflated_sharpe_uses_full_trial_universe_and_expected_maximum():
    trial_sharpes = [0.2, 0.4, 0.1, 0.3, 0.7, -0.1, 0.25, 0.5]
    result = deflated_sharpe_ratio(
        observed_sharpe=0.7,
        trial_sharpes=trial_sharpes,
        sample_count=252,
        skewness=-0.2,
        kurtosis=4.0,
    )
    assert result.trial_count == len(trial_sharpes)
    assert result.expected_max_sharpe > sum(trial_sharpes) / len(trial_sharpes)
    assert 0.0 <= result.probability <= 1.0


def test_deflated_sharpe_rejects_incomplete_or_non_finite_trial_history():
    with pytest.raises(ValueError, match="at least two"):
        deflated_sharpe_ratio(0.5, [0.5], 252)
    with pytest.raises(ValueError, match="finite"):
        deflated_sharpe_ratio(0.5, [0.2, float("nan")], 252)


def test_cscv_pbo_returns_complete_split_diagnostics():
    rng = random.Random(71)
    returns = [
        [
            0.001 + rng.gauss(0.0, 0.01),
            rng.gauss(0.0, 0.012),
            -0.0002 + rng.gauss(0.0, 0.008),
            0.0003 + rng.gauss(0.0, 0.02),
        ]
        for _ in range(160)
    ]
    result = combinatorially_symmetric_cross_validation(returns, fold_count=8)
    assert result.split_count == 70
    assert len(result.logits) == 70
    assert len(result.selected_in_sample_strategies) == 70
    assert len(result.selected_out_of_sample_percentiles) == 70
    assert 0.0 <= result.probability_of_backtest_overfitting <= 1.0
    assert all(math.isfinite(value) for value in result.logits)


def test_cscv_rejects_malformed_or_non_finite_return_matrices():
    with pytest.raises(ValueError, match="rectangular"):
        combinatorially_symmetric_cross_validation(
            [[0.1, 0.2], [0.2], [0.1, 0.3], [0.0, 0.1],
             [0.1, 0.2], [0.2, 0.3], [0.1, 0.1], [0.2, 0.2]],
            fold_count=4,
        )
    with pytest.raises(ValueError, match="finite"):
        combinatorially_symmetric_cross_validation(
            [[0.1, float("nan")]] * 16,
            fold_count=4,
        )


def test_cscv_requires_even_folds_and_bounded_combinatorial_work():
    data = [[0.01 * (i % 3), 0.02 * ((i + 1) % 4)] for i in range(32)]
    with pytest.raises(ValueError, match="even integer"):
        combinatorially_symmetric_cross_validation(data, fold_count=5)
    with pytest.raises(ValueError, match="maximum_splits"):
        combinatorially_symmetric_cross_validation(
            data, fold_count=8, maximum_splits=10
        )
