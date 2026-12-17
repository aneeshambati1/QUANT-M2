"""Tests for the Hansen SPA stationary-bootstrap diagnostic."""
import numpy as np
import pytest

from quant_next.evaluation.spa_test import hansen_spa_test


def test_spa_detects_a_strong_benchmark_relative_edge_deterministically():
    rng = np.random.default_rng(91)
    n = 240
    benchmark_relative = np.column_stack([
        rng.normal(0.0025, 0.006, n),
        rng.normal(-0.0005, 0.009, n),
        rng.normal(0.0002, 0.012, n),
    ])
    first = hansen_spa_test(benchmark_relative, bootstrap_samples=299, seed=11)
    second = hansen_spa_test(benchmark_relative, bootstrap_samples=299, seed=11)

    assert first == second
    assert first.observations == n
    assert first.strategies == 3
    assert first.selected_strategy_index == 0
    assert 0.0 < first.p_value <= 1.0
    assert first.critical_value_90 <= first.critical_value_95 <= first.critical_value_99
    assert first.recentering_method == "hansen_consistent_recentring"


def test_spa_rejects_invalid_matrix_and_options():
    with pytest.raises(ValueError, match="30 rows"):
        hansen_spa_test(np.ones((20, 2)), bootstrap_samples=99)
    with pytest.raises(ValueError, match="finite"):
        values = np.ones((40, 2))
        values[0, 0] = np.nan
        hansen_spa_test(values, bootstrap_samples=99)
    with pytest.raises(ValueError, match="long-run variance"):
        hansen_spa_test(np.ones((40, 2)), bootstrap_samples=99)
    with pytest.raises(ValueError, match="at least 99"):
        hansen_spa_test(np.random.default_rng(1).normal(size=(40, 2)), bootstrap_samples=20)
    with pytest.raises(ValueError, match="block_length"):
        hansen_spa_test(np.random.default_rng(1).normal(size=(40, 2)), bootstrap_samples=99, block_length=1)
