# Research selection-bias diagnostics

QUANT-M2 exposes two additional statistical diagnostics in quant_next.evaluation:

- Probabilistic Sharpe Ratio (PSR), for the probability that a per-period Sharpe exceeds a specified benchmark while accounting for sample count, skewness and Pearson kurtosis.
- Deflated Sharpe Ratio (DSR), which uses the empirical distribution of all registered trial Sharpe estimates to estimate an expected-maximum benchmark before applying PSR.
- Combinatorially Symmetric Cross-Validation (CSCV) Probability of Backtest Overfitting (PBO), which measures how often a strategy selected as the in-sample winner ranks at or below the out-of-sample median.

Example:

```python
from quant_next.evaluation.selection_bias import (
    deflated_sharpe_ratio,
    combinatorially_symmetric_cross_validation,
)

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
```

## Interpretation and limits

Sharpe values in PSR/DSR must be expressed in the same per-observation units as the supplied sample count and return moments. The DSR normal-order-statistic approximation does not make correlated trials independent; the trial universe and effective number of independent trials must be justified and documented.

CSCV is a symmetric selection-bias diagnostic, not a chronological forecast test. It does not respect causal deployment order on its own, and must not replace nested walk-forward testing, label-aware purging/embargo, sealed holdouts, or prospective paper trading. Inputs must be a complete aligned return matrix; missing values are rejected rather than imputed.

The current package does not claim a Superior Predictive Ability (SPA) test, a complete nested-selection backtester, Ex-Top-k attribution, or a sealed unseen holdout. Those remain separate research-governance deliverables. Synthetic/unit tests prove implementation behavior only, not investment performance.
