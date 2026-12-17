"""Tests for research selection-bias diagnostics."""
import numpy as np
import pytest

from quant_next.evaluation.selection_bias import (
    deflated_sharpe_ratio,
    probability_of_backtest_overfitting,
)


def test_deflated_sharpe_penalizes_multiple_trials():
    rng = np.random.default_rng(7)
    returns = rng.normal(0.001, 0.01, 600)
    one_trial = deflated_sharpe_ratio(returns, trials=1)
    many_trials = deflated_sharpe_ratio(returns, trials=500)

    assert one_trial.observations == 600
    assert many_trials.trials == 500
    assert many_trials.expected_max_sharpe_per_period > one_trial.expected_max_sharpe_per_period
    assert many_trials.probability_sharpe_exceeds_benchmark < one_trial.probability_sharpe_exceeds_benchmark
    assert 0.0 <= many_trials.probability_sharpe_exceeds_benchmark <= 1.0


def test_deflated_sharpe_rejects_invalid_inputs():
    with pytest.raises(ValueError, match="three"):
        deflated_sharpe_ratio([0.01, 0.02], trials=2)
    with pytest.raises(ValueError, match="volatility"):
        deflated_sharpe_ratio([0.01] * 20, trials=2)
    with pytest.raises(ValueError, match="finite"):
        deflated_sharpe_ratio([0.01, float("nan"), 0.02], trials=2)
    with pytest.raises(ValueError, match="positive integer"):
        deflated_sharpe_ratio([0.01, 0.02, 0.03], trials=0)


def test_pbo_enumerates_cscv_complements_and_is_bounded():
    scores = np.array([
        [0.03, 0.01, 0.02],
        [0.02, 0.01, 0.00],
        [0.01, 0.02, 0.01],
        [0.00, 0.03, 0.02],
        [0.02, 0.00, 0.01],
        [0.01, 0.02, 0.03],
    ])
    result = probability_of_backtest_overfitting(scores)

    assert result.blocks == 6
    assert result.strategies == 3
    assert result.combinations == 20
    assert len(result.logits) == 20
    assert len(result.selected_strategy_indices) == 20
    assert 0.0 <= result.probability_overfit <= 1.0
    assert 0.0 < result.median_oos_rank_fraction < 1.0


def test_pbo_ties_are_not_counted_as_below_median():
    result = probability_of_backtest_overfitting(np.ones((4, 2)))
    assert result.combinations == 6
    assert result.probability_overfit == 0.0
    assert all(value == 0.0 for value in result.logits)


def test_pbo_rejects_invalid_shapes_nonfinite_and_excess_combinations():
    with pytest.raises(ValueError, match="even"):
        probability_of_backtest_overfitting(np.ones((5, 2)))
    with pytest.raises(ValueError, match="two"):
        probability_of_backtest_overfitting(np.ones((4, 1)))
    with pytest.raises(ValueError, match="finite"):
        probability_of_backtest_overfitting([[1.0, float("nan")]] * 4)
    with pytest.raises(ValueError, match="above limit"):
        probability_of_backtest_overfitting(np.ones((10, 2)), max_combinations=5)
