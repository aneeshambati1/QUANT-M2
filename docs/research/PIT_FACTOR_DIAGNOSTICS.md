# PIT factor diagnostics

## Purpose

The PIT factor diagnostics evaluator is a descriptive research screen for fixed,
pre-registered factor scores. It evaluates the association between a PIT
cross-sectional score and later realized returns. It does not fit a model,
choose factor weights, claim a strategy is profitable, estimate a probability
of profit, or authorize an allocation.

## Input contract

Each evaluation sample requires a canonical instrument UUID, a decision
session, a strictly later realized-label start and end session, one supported
forward-return horizon, a factor score,
realized security return, benchmark return, sector, the exact PIT
cross-sectional input SHA-256, and one or more 32-character PIT source
revision IDs. Per instrument, label windows must be chronologically
non-overlapping. All samples in one diagnostics run must use the same
forward-return horizon, and all securities in a given decision session must
share the same cross-sectional input digest. Samples are grouped by decision
session; sessions below the
minimum cross-sectional size are excluded, and the evaluator fails closed if
too few usable sessions remain.

The input data must already have passed the canonical exchange calendar,
source permission, point-in-time universe, corporate-action, and availability
checks. This diagnostic module does not acquire or authenticate a market-data
licence. Synthetic fixtures test the formulas and rejection rules only.

## Diagnostics

For each usable decision session, the evaluator reports:

- Spearman rank information coefficient between factor score and realized
  security return, with tied values assigned average ranks.
- Sector-neutral rank information coefficient, computed within each
  sufficiently populated sector and aggregated by degrees of freedom.
- Top and bottom score-bucket returns, using a tie-inclusive cutoff so equal
  factor scores are not split arbitrarily.
- Top and bottom benchmark-relative returns and the top-minus-bottom
  cross-sectional spread.
- Top-bucket Jaccard churn between sequential evaluation sessions (one minus
the set-overlap ratio; this is a composition-change diagnostic, not a weighted
portfolio turnover or transaction-cost estimate).

The report aggregates these per-session metrics and retains a digest of all
evaluation sample fields plus the union of PIT source revision IDs. It explicitly sets
allocation_eligible=false and profitability_validated=false.

## Interpretation and next stage

Positive rank IC or a positive top-minus-bottom spread is only an association
screen. It does not include realized broker fees, taxes, market impact, capacity
or portfolio constraints, and it is not a net strategy return. It should be
used to compare fixed hypotheses and ablations before the candidate proceeds
to the canonical prepared-session backtester with licensed quotes, real ADV,
the shared transaction-cost model, statutory costs and a benchmark TRI.

Run the full unit and integration suite with python -m pytest -q. The
diagnostic report can also be generated from a source-attributed sample JSON:

    quant-m2-factor-diagnostics \
      --input evidence/factor-samples.json \
      --output reports/factor-diagnostics.json \
      --minimum-cross-section 20 \
      --minimum-sector-members 5 \
      --minimum-sessions 5

Each sample must encode Decimal values as strings and include exact PIT
revision IDs and the per-session cross-sectional input digest. Output writes
are atomic. Keep the experiment pre-registered and use the existing purged
walk-forward, DSR, PBO, SPA, sealed-holdout and independent promotion gates for
any later strategy review. Never repeatedly tune against the sealed holdout.
