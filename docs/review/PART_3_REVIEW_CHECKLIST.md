# QUANT-M2 Part 3 review checklist

## PIT earnings surprise / PEAD
- [ ] The new family consumes raw-archived CSV bytes and checks exact SHA-256 and byte length.
- [ ] Calendar CSV includes session_date,session_close_at with timezone-aware session close times, verified against official sessions.
- [ ] After-close announcements map to the first tradable session after the release, not the release's date by assumption.
- [ ] P(-5) uses exactly five exchange sessions before the mapped event session.
- [ ] Actual EPS revision and announcement timestamp are source-backed, aware, and unambiguous.
- [ ] Analyst estimates were issued and publicly available within the 90-day window and by the announcement time.
- [ ] Latest estimate per analyst is used; conflicting latest estimates are rejected.
- [ ] At least three distinct analysts remain after PIT filtering.
- [ ] Actual, estimate and price records have matching share-basis identifiers.
- [ ] Price is positive and explicitly split-adjusted.
- [ ] Input files' public availability and raw-archive ingestion times do not leak information past the announcement/decision cutoff.
- [ ] Exact BACKTEST permission is checked for all four source data types under SYSTEM_REPLAY.
- [ ] Evidence grades reflect reviewed underlying documents; synthetic test grades are never treated as real.
- [ ] The metric is described as a price-scaled SUE proxy, not a time-series standardized forecast-error z-score.
- [ ] No expected edge, calibrated win probability, allocation eligibility or profitability claim is emitted by discovery.

## Evaluation and promotion controls
- [ ] Mechanism hypothesis, failure conditions, horizons, cost assumptions and baselines are frozen before outcomes are inspected.
- [ ] Event-day response is separated from later PEAD horizons.
- [ ] Purged/embargoed chronological evaluation is used; no overlapping labels leak across folds.
- [ ] Full started/failed/completed trial count is reconciled to the append-only trial ledger.
- [ ] DSR, PBO and SPA are assessed on the full trial universe.
- [ ] The holdout data is withheld outside the registry itself; storage access control is enforced separately.
- [ ] The one-time holdout evaluation is independently reviewed; no tuning/retries on the holdout.
- [ ] Net costs and tax estimates are based on reviewed source evidence; unverified legacy assumptions are not represented as authoritative.
- [ ] Prospective shadow/paper sessions, fills, partial fills, rejected orders and operational incidents are reconciled.
- [ ] The promotion gate remains human-review-only; automatic promotion remains false.
- [ ] No live broker route or real-money order path is enabled.

## Test and evidence boundary
- [ ] Full CI is green on the exact Part 3 commit.
- [ ] New PIT earnings tests use synthetic fixture records only.
- [ ] No real NSE/BSE earnings/estimates archive, licensed vendor access, or prospective profit result is claimed by this PR.
