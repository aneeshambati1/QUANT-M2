# Multi-horizon PIT walk-forward validation

QUANT-M2 fits one frozen distributional model per target horizon. The
multi-horizon runner makes those independent runs repeatable and produces a
single hash-inventoried evidence directory. It does not combine the models or
pool residuals between horizons.

## Inputs

Prepare a separate source-backed PIT training dataset for each supported
horizon: 21, 63, 126, 189, 252 or 378 exchange sessions. Each dataset must be
created by `quant-m2-data build-pit-training-dataset` using the same reviewed
PIT universe, explicit official exchange-session calendar, licensed EOD and
corporate-action sources, and a horizon-matched matured-label specification.

Each horizon also needs its own predeclared split manifest with at least two
expanding-window folds. A fold is an object containing
`training_cutoff`, `evaluation_start`, and `evaluation_cutoff` dates in
`YYYY-MM-DD` form. The runner rejects non-increasing training cutoffs,
overlapping OOS evaluation windows, invalid dataset hashes and examples
labelled with a different horizon.

Paths in the manifest are relative to the manifest directory and must remain
inside it. Example:

~~~json
{
  "schema_version": 1,
  "operation": "pit_multi_horizon_validation",
  "horizons": [
    {
      "horizon_sessions": 21,
      "dataset_json": "datasets/horizon-21.json",
      "split_manifest_json": "splits/horizon-21.json"
    },
    {
      "horizon_sessions": 63,
      "dataset_json": "datasets/horizon-63.json",
      "split_manifest_json": "splits/horizon-63.json"
    },
    {
      "horizon_sessions": 126,
      "dataset_json": "datasets/horizon-126.json",
      "split_manifest_json": "splits/horizon-126.json"
    }
  ]
}
~~~

## Run

Install the project in the research environment, then write results to a new,
non-existent output directory. The command refuses to overwrite an existing
directory and removes partial output if any horizon fails.

~~~bash
quant-m2-validate-horizons \
  --manifest research/multi-horizon/manifest.json \
  --output-dir reports/multi-horizon-oos-2026-12-18 \
  --minimum-training-samples 30 \
  --minimum-residual-samples 100 \
  --minimum-evaluation-samples 100 \
  --ridge-alpha 1.0 \
  --nominal-interval-coverage 0.90
~~~

The output contains one walk-forward report and one folder of fold models,
reports and hashes per horizon, plus a top-level `summary.json`. The summary
records dataset and split hashes, OOS sample counts, artifact hashes and
explicit non-promotion fields.

## Interpretation and limits

This tool orchestrates independent one-horizon walk-forward fits. It does
**not** establish that forecast calibration is adequate, that horizon metrics
are comparable, or that allocation across horizons improves portfolio
wealth. The summary explicitly records:

- no residual pooling across horizons;
- no model blending across horizons;
- no calibration approval;
- no allocation eligibility;
- no strategy promotion; and
- no real-money execution.

Review the fold-level Brier score, quantile hit rates, pinball loss, interval
coverage, expected-return MAE, sample counts and performance stability
independently for each horizon. Require a source/provenance audit and
independent reviewer approval before any separate forecast approval workflow.
Synthetic fixtures and a green CI run validate software behavior only, not
market-data completeness or profitability.
