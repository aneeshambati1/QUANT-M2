# Part 3 — point-in-time earnings surprise / PEAD research

**Status:** research-only discovery implementation. It does not establish a profitable strategy, allocate capital, or place orders.

## What Part 3 adds

PITEarningsSurpriseFamily is a separate, stricter earnings-event discovery path alongside the older DisclosureFlowFamily. It derives candidate signals only from exact archived source bytes and a point-in-time source registry.

The signal uses the price-scaled unexpected-EPS form:

\[
SUE_{i,t} = \frac{EPS_{i,t} - FEPS_{i,t}}{P_{i,t-5}}
\]

where FEPS is the median of the latest eligible estimate from each analyst, and P(t-5) is the split-basis-matched closing price five exchange sessions before the first tradable session after the announcement.

A 2025 PEAD paper describes this SUE scaling, the 90-calendar-day analyst estimate window, latest-per-analyst selection and median consensus. It is a US-market study and is a methodological reference—not evidence that PEAD works in India:
https://www.paris-december.eu/sites/default/files/papers/2025/6410_lywang_2025_complete.pdf

This implementation labels the measure a **price-scaled SUE proxy**, not a time-series-standardized forecast-error z-score. A genuine time-series z-score would require a long, PIT-stamped history of forecast errors by issuer/fiscal period and a separately specified dispersion estimator. It does not infer missing forecast-error histories.

## Input contract

PITEarningsInputFiles points to four exact raw-archived CSV files in PersistentPITStore. The family reads the bytes back from the archive, verifies SHA-256 and byte length, and parses those bytes itself. It does not accept caller-supplied parsed actuals, analyst estimates, calendar rows or prices.

### Calendar CSV

Required headers: session_date,session_close_at.

- session_date is YYYY-MM-DD in Asia/Kolkata.
- session_close_at is an ISO-8601 timezone-aware timestamp.
- Dates and close timestamps must be strictly ordered.
- A source/reviewer must verify special sessions and exchange holidays; a weekday-generated calendar is not an official exchange calendar.

Example (synthetic only):

    session_date,session_close_at
    2025-01-02,2025-01-02T15:30:00+05:30
    2025-01-03,2025-01-03T15:30:00+05:30

The event session is the first calendar session whose close timestamp is strictly after the announcement timestamp. This handles pre-open, intraday, after-close and non-trading-day releases without assuming that the announcement's calendar date is always the tradable session. The five-session reference price is counted back from that mapped session.

### Actual EPS CSV

Required headers:

    instrument_id,fiscal_period,revision_id,eps_actual,announcement_at,share_basis_id

instrument_id must be a canonical PIT instrument UUID. announcement_at must be an ISO-8601 timezone-aware release timestamp. revision_id identifies the actual EPS revision. Conflicting same-time actual revisions are rejected. The actuals file's source publication time must be no later than the release; the archived source bytes must also be available by the scan cutoff.

Use a source file whose public_available_at refers to the actuals information in that file. Do not combine later backfilled actuals with an earlier file-level availability timestamp.

### Analyst consensus CSV

Required headers:

    instrument_id,fiscal_period,analyst_id,eps_estimate,issued_at,public_available_at,share_basis_id

The family:
- keeps estimates issued within the preceding 90 calendar days;
- requires both issue/publication timestamps no later than the earnings announcement;
- keeps only each analyst's latest estimate;
- rejects conflicting latest estimates for the same analyst/time;
- requires at least three eligible analysts;
- takes the median estimate.

Rows with missing/naive/future timestamps are not accepted. The raw estimate file must itself have been publicly available and system-ingested by the announcement timestamp. RESEARCH permission alone is insufficient; the source must have exact BACKTEST permission.

### Adjusted-price CSV

Required headers:

    instrument_id,session_date,close_price,public_available_at,share_basis_id,split_adjusted

Only a positive, split-adjusted close exactly five sessions before the mapped event session is accepted. The price row must have the same share-basis identifier as the actual EPS and estimates. split_adjusted must be explicitly true.

The example above is synthetic. A production file must carry provider/exchange evidence, source hashes, and correct per-row public availability.

## Source registrations and evidence grades

The following exact data types must be registered with SourceRegistry and authorized for BACKTEST under SYSTEM_REPLAY at the decision cutoff:

| Input | Required data type | Accepted caller-supplied grade |
|---|---|---|
| Calendar | exchange_calendar | verified_exchange |
| Actual EPS | quarterly_eps_actuals | verified_issuer or verified_vendor |
| Analyst estimates | analyst_eps_estimates | verified_vendor |
| Prices | adjusted_prices | verified_exchange |

Grades are evidence assertions passed by the caller/reviewer. The software verifies archive integrity and registered permission metadata; it does not independently authenticate an exchange seal, vendor licence, issuer document or legal entitlement. Never label a source verified_* without the corresponding archived document and human review.

The four input files are checked against publication time and local archive-ingestion time. The source registry is queried for the exact source/data type and BACKTEST use. A source that was ingested after the event cannot be used to reconstruct a signal as though it had been available beforehand.

## Output and limitations

The family emits only positive surprise candidates above the configured price-scaled SUE floor. It includes the actual EPS, median consensus, analyst count, P(-5), share basis and source hashes in raw_features.

It intentionally sets:
- estimated_edge = None;
- confidence_score = None;
- allocation_eligible = false;
- profitability_validated = false.

A signal is not a forecast, probability of profit or trade instruction. No position size is supplied. The older DisclosureFlowFamily remains in place for compatibility; it is not retroactively upgraded by this PR.

The scan is designed to be an auditable event-discovery stage. A separate research study must still evaluate:
1. announcement-day reaction separately from post-announcement drift;
2. 21/63/126-session outcomes and survival/exit behaviour;
3. market, sector and investable-universe-adjusted return;
4. spread, impact, fees, taxes, partial fills, halts, circuits and delisted-name coverage;
5. event clustering and shared causal-source dependence;
6. regime/stability and parameter sensitivity;
7. full-trial multiple-testing controls and a one-time sealed holdout;
8. prospective shadow/paper outcomes with reconciled fills and incidents.

The repository already provides purged walk-forward folds, a durable canonical paper-stack backtester, the trial ledger, DSR/PBO/SPA diagnostics, a single-use sealed-holdout registry and a human-review promotion gate. Part 3 uses these existing controls rather than introducing weaker duplicate gates.

**Sealed-holdout caveat:** the append-only registry records a snapshot/manifest digest and one evaluation digest. It does not encrypt the underlying data or enforce permissions on the data files. The holdout snapshot must remain in a separately access-controlled store and be withheld from model developers until the independent evaluation is authorized.

**Prospective-validation caveat:** these components provide the registry, canonical paper execution and evidence gate. They do not, by themselves, prove that a full prospective shadow/paper programme has been run or that an operational feed continuously captures every new earnings release. That requires real source permissions, source ingestion, and actual prospective observations.

No automatic promotion, live broker routing or real-money trading is introduced by Part 3.
