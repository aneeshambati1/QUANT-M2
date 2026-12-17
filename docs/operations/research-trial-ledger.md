# Research trial ledger

`SQLiteTrialLedger` stores preregistered trials as an append-only event history. Completed, failed, and still-running trials are retained so multiple-testing corrections include every attempt.

```python
from quant_next.evaluation.experiment_manifest import ManifestBuilder
from quant_next.evaluation.trial_ledger import SQLiteTrialLedger

manifest = (
    ManifestBuilder("momentum-12-1")
    .with_code_version("git-commit-sha")
    .with_data_snapshot("immutable-pit-snapshot-id")
    .with_parameters({"lookback_sessions": 252})
    .with_random_seed("bootstrap", 7)
    .build()
)

ledger = SQLiteTrialLedger("state/research-trials.sqlite")
trial_id = ledger.start_trial(manifest, metadata={"family": "momentum"})
try:
    # Run the experiment and collect out-of-sample results.
    results = {"oos_sharpe": "0.7", "max_drawdown": "-0.14"}
    ledger.complete_trial(
        trial_id,
        results_summary=results,
        conclusion="Evidence did not clear the promotion threshold.",
        passed_promotion_gate=False,
        promotion_reason="Insufficient sealed holdout evidence",
    )
except Exception as exc:
    ledger.fail_trial(
        trial_id, error_type=type(exc).__name__, message=str(exc)
    )
    raise
finally:
    ledger.close()
```

The manifest must include a code version and immutable data-snapshot identifier. Results must be finite JSON values. A trial has one terminal transition, and event rows cannot be updated or deleted through SQLite. The ledger is local, single-node research infrastructure; it is not a distributed service or backup system. Do not store API keys, credentials, or personal data in trial metadata.

This ledger records trial history and multiple-testing counts. It does not calculate DSR, PBO, SPA, train a forecasting model, or certify a strategy as profitable.
