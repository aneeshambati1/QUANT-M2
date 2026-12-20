# Research selection-bias diagnostics

QUANT-M2 exposes two additional statistical diagnostics in quant_next.evaluation:

- Probabilistic Sharpe Ratio (PSR), for the probability that a per-period Sharpe exceeds a specified benchmark while accounting for sample count, skewness and Pearson kurtosis.
- Deflated Sharpe Ratio (DSR), which uses the empirical distribution of all registered trial Sharpe estimates to estimate an expected-maximum benchmark before applying PSR.
- Combinatorially Symmetric Cross-Validation (CSCV) Probability of Backtest Overfitting (PBO), which measures how often a strategy selected as the in-sample winner ranks at or below the out-of-sample median.
- Hansen's Superior Predictive Ability (SPA) test, using aligned benchmark-relative per-period returns, Newey-West HAC studentization, Hansen-consistent recentering, and a stationary bootstrap with a reproducible seed.

Example:

```python
from quant_next.evaluation.selection_bias import (
    deflated_sharpe_ratio,
    combinatorially_symmetric_cross_validation,
)
from quant_next.evaluation.spa_test import hansen_spa_test

dsr = deflated_sharpe_ratio(
    observed_sharpe=0.72,
    trial_sharpes=[0.15, 0.31, 0.42, 0.55, 0.72],
    sample_count=252,
    skewness=-0.2,
    kurtosis=4.1,  # Pearson, non-excess kurtosis
)

# T x N matrix: rows are aligned observations, columns are trial strategies.
pbo = combinatorially_symmetric_cross_validation(
    strategy_returns,
    fold_count=8,
)

# T x N matrix of aligned per-period strategy-minus-benchmark returns.
spa = hansen_spa_test(
    benchmark_relative_returns,
    bootstrap_samples=999,
    seed=7,
)
```

## Interpretation and limits

Sharpe values in PSR/DSR must be expressed in the same per-observation units as the supplied sample count and return moments. The DSR normal-order-statistic approximation does not make correlated trials independent; the trial universe and effective number of independent trials must be justified and documented.

CSCV is a symmetric selection-bias diagnostic, not a chronological forecast test. It does not respect causal deployment order on its own, and must not replace nested walk-forward testing, label-aware purging/embargo, sealed holdouts, or prospective paper trading. Inputs must be a complete aligned return matrix; missing values are rejected rather than imputed.

The SPA input is a rectangular matrix of strategy-minus-benchmark returns with identical chronological observations and per-period units. Its finite-bootstrap p-value depends on the pre-registered candidate family, bootstrap count, block length, HAC lag, and seed. It does not repair omitted or retrospectively selected trials, and it is not a replacement for chronological out-of-sample evidence.

Forecast calibration records are bound to one supported horizon and one model version per evaluation batch. The resulting `CalibrationMetrics` carries that provenance; a `DistributionalForecast` rejects mismatched metadata, and allocation eligibility rejects missing horizon/model provenance. This prevents a calibration result for one horizon or model revision from being attached to another forecast. The evaluator remains a diagnostic: chronological OOF generation, label purging/embargo, and an independently governed model registry are still required.

The package includes a single-use sealed-holdout registry in `quant_next.evaluation.sealed_holdout`. It records a frozen dataset digest and manifest digest before evaluation, permits one result digest, rejects duplicate snapshot identities, and stores append-only, hash-verified events. Promotion review can reconcile this registry with the append-only trial ledger through `assess_promotion_evidence_against_registries`; the evidence's snapshot, manifest, result digest, and timestamps must match the recorded lifecycle. Ex-Top-1/5/10 attribution must also use the full evaluation sample.

This is a control-plane record, not a secure data vault: it does not encrypt the holdout or prevent an operator with filesystem access from viewing it. Keep the actual dataset in separately access-controlled storage, restrict access until the evaluation is authorised, and back up the registry with the trial ledger. A complete nested-selection backtester and independent prospective evaluation are still required. Synthetic/unit tests prove implementation behavior only, not investment performance.
