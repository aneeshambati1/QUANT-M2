# Independent strategy validation protocol

**Status: protocol and controls are implemented; no real-data strategy result is certified.** The repository currently has no imported, independently licensed historical dataset that satisfies the intake contract. This protocol must be run only after the real-data intake audit and source review pass.

## 1. Freeze the research question before looking at results

Create one immutable experiment manifest per strategy family and one for the combined regime router. Record:

- Exact code commit, data snapshot and source/permission revisions.
- PIT universe definition, exchange calendar and sample period.
- Decision timestamp and feature availability semantics.
- Strategy-family definition, signal thresholds and parameter values.
- Forecast horizon, label construction and actual label/dependence end.
- Benchmark, fee/tax model, turnover and capacity limits.
- AUM/cost stress grid, trial budget, random seeds and explicit kill rules.
- A separately reserved sealed holdout period and its access owner.

Do not use the same sealed period to tune parameters, choose strategy families, or select among variants. Count every attempted configuration in the append-only trial ledger, including failed and abandoned trials.

## 2. Data admission before model evaluation

Run `quant-m2-audit-intake` against a completed copy of `configs/historical_experiment_intake.template.json`. A clean result is still `REVIEW_REQUIRED`; a human reviewer must confirm:

1. The signed licence/terms actually permit the intended historical backtest and all relevant data types.
2. Every dataset source ID maps to a reviewed permission record and the source documents match their hashes.
3. The calendar includes special sessions and closures; the PIT universe includes delistings, suspensions, series changes and effective dates.
4. Raw OHLCV, corporate actions and adjustment methodology reconcile across source files.
5. Quotes contain genuine bid/ask and displayed size at the decision time. EOD bars must not be relabelled as quotes.
6. Restrictions, sector membership, benchmark TRI, effective-dated taxes and fees cover the full experiment period.
7. Coverage gaps and unresolved identities are quantified; do not silently forward-fill or drop adverse cases.

Use `quant-m2-data audit-coverage` with the explicit archived calendar and universe files for the store-level EOD coverage audit. Its output is coverage evidence, not a licence or proof of universe completeness.

## 3. Chronological, family-by-family validation

Evaluate each family independently before testing the regime router:

- `momentum_cross_sectional`
- `reversal_cross_sectional`
- `volatility_timing` (observe-only unless a separately approved entry hypothesis exists)
- Any future family, such as sector rotation, only after its own pre-registered hypothesis and evidence package exists.

For every family, use identical dates, PIT universe rules, portfolio constraints, execution assumptions and benchmark series. Compare against at least the official NIFTY 500 TRI and the separately constructed investable-universe benchmark. Include a cash baseline where relevant.

Use expanding chronological folds. Training labels must be fully matured before each decision cutoff. Purge each sample by its actual label/dependence end and embargo validation observations before reuse. The existing `PITTrainingDatasetBuilder` and `build_purged_walk_forward_folds` implement parts of this control; do not replace actual session calendars with weekday counts.

Keep training, residual calibration, model selection and final evaluation periods disjoint. Report calibration, coverage, pinball loss, Brier score and out-of-distribution diagnostics alongside portfolio results. A high-ranked discovery signal is not a calibrated return forecast.

## 4. Portfolio and execution robustness

Run the canonical paper-engine simulation with the complete quote/forecast/scenario universe, incumbents and independent risk checks intact. Test:

- One family at a time, then the versioned regime router, then a no-routing baseline.
- AUM and transaction-cost multipliers fixed before evaluation.
- Effective-dated taxes, fees, spread, impact, partial fills, unfilled orders and capacity.
- Turnover, drawdown, concentration, sector exposure, cash drag and tail losses.
- Sensitivity to delayed data, missing sessions, delisted names and corporate-action corrections.

Do not count an order submission as a fill or a fill as proof of executable historical capacity. Preserve every trial and execution journal.

## 5. Multiple-testing and holdout controls

Use the existing research diagnostics on aligned, same-date, benchmark-relative returns:

- Deflated Sharpe Ratio (DSR) to account for the number and dispersion of trials.
- Probability of Backtest Overfitting (PBO) as a selection-bias diagnostic.
- Hansen Superior Predictive Ability (SPA) test with dependence-aware bootstrap.

These diagnostics complement, not replace, chronological out-of-sample folds. Report trial dependence and assumptions; DSR's effective independent trial count is uncertain when candidates are correlated.

Freeze the final holdout snapshot and manifest in `SealedHoldoutRegistry` before evaluation. The registry enforces a single recorded evaluation, but it does not secure the underlying files: keep the snapshot access-controlled and unavailable to strategy developers until the evaluation is authorised.

## 6. Independent review gate

The current `PromotionPolicy` defaults require at least:

| Control | Default threshold |
|---|---:|
| Chronological evaluation observations | 252 |
| Walk-forward folds | 5 |
| Deflated Sharpe probability | 0.95 |
| PBO | At most 0.10 |
| Hansen SPA p-value | At most 0.05 |
| Prospective paper sessions | 60 |
| Unresolved operational incidents | 0 |

The gate also requires verified PIT data grade, costs and taxes, positive net annualized return, full Ex-Top-1/5/10 attribution, single-use holdout and reconciled prospective paper sessions. These are minimum review thresholds, not guarantees of future performance. The gate returns eligibility for independent human review only; it never promotes a strategy automatically.

## 7. Required output package

For every family and the combined router, archive:

- Frozen preregistration and exact code/data/source hashes.
- Data coverage and exception reports.
- Per-fold predictions, forecasts, calibration and portfolio metrics.
- Gross and net returns, benchmark-relative returns, costs, taxes and turnover.
- DSR, PBO, SPA, trial ledger and all failed trials.
- AUM/cost/capacity sensitivity and execution journals.
- Sealed-holdout freeze/evaluation events.
- Independent reviewer decision, limitations and explicit non-promotion reasons.

**No strategy should be called validated, profitable or deployable until this package is complete and independently reviewed.** All work remains research/paper-only; no live order path is authorised.
