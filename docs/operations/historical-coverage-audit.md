# Historical PIT coverage audit

**Scope:** operator-supplied NSE/BSE evidence only. This command does not download data, infer missing sessions, or certify that an exchange universe file is complete.

## What the audit checks

The command quant-m2-data audit-coverage reads the exact calendar and historical-universe CSV bytes that it archives into PersistentPITStore. Their hashes are checked again before parsing. If a caller supplies parsed rows through the Python API, those rows must exactly equal the rows parsed from the archived CSV.

The audit then compares those source rows with fact_eod_ohlcv_raw and checks:

- calendar and universe snapshots exist for every expected session;
- every expected trading instrument/series has an EOD row, and unexpected rows are surfaced;
- suspension, delisting, not-yet-listed, official-no-trade and unknown statuses remain distinct;
- instrument identity is resolved; unknown publication or system-ingestion timestamps fail closed;
- EOD source files exist in the raw archive, byte length and SHA-256 match, and the EOD row was not system-ingested before its raw file was archived;
- each calendar, universe and EOD source is explicitly allowed for BACKTEST by the bitemporal SourceRegistry at the requested system-replay cutoff;
- calendar, universe and each EOD source have an explicit data-quality grade.

A permission to use a source is not proof that its data is complete. The report uses the lowest source grade across the calendar, universe and EOD sources.

## Input file formats

### Calendar CSV

Required header: session_date.

One row per actual exchange trading session, sorted in strictly increasing order, using YYYY-MM-DD. Include special sessions (including weekend/special sessions) and exclude confirmed non-trading dates. Do not generate a weekday calendar and call it official.

    session_date
    2025-01-02
    2025-01-03
    2025-01-06

### Historical universe/status CSV

Required headers: session_date,instrument_id,status. Optional header: series.

One row for each instrument/session pair in the intended historical universe. instrument_id must be the stable instrument ID from the PIT security master—not a current ticker. Allowed status values:

| Status | Meaning |
|---|---|
| trading_required | An EOD observation is expected; series is mandatory. |
| suspended | Explicitly suspended on that session; do not invent a price. |
| delisted | Explicit delisted state. Keep the historical instrument in the source snapshot. |
| not_yet_listed | Not yet listed on that session. |
| official_no_trade | Source-backed official no-trade condition. |
| unknown | Status is not known; the report is unverifiable. |

Example:

    session_date,instrument_id,status,series
    2025-01-02,INSTRUMENT-UUID-A,trading_required,EQ
    2025-01-02,INSTRUMENT-UUID-B,suspended,
    2025-01-02,INSTRUMENT-UUID-C,delisted,
    2025-01-03,INSTRUMENT-UUID-A,trading_required,EQ
    2025-01-03,INSTRUMENT-UUID-B,trading_required,EQ
    2025-01-03,INSTRUMENT-UUID-C,delisted,

A missing universe row is not interpreted as “not listed.” It is a missing universe snapshot. Likewise, a current constituents file is not a historical universe.

## Required source permission registrations

Register these source IDs before auditing:

- calendar source ID with data type exchange_calendar;
- universe source ID with data type historical_universe_status;
- every EOD source ID already present in fact_eod_ohlcv_raw with data type eod_ohlcv.

Each registration must have a reviewed source/terms document SHA-256, review reference, reviewer and timezone-aware timestamps. Only a BACKTEST permission that was system-ingested by the replay cutoff is accepted. A local operator flag is not a licence or legal review.

Example shape (replace every placeholder with actual reviewed evidence; do not copy the example hash):

    quant-m2-data register-source \
      --store-dir ./data/pit \
      --source-id official-nse-calendar \
      --provider-name "NSE" \
      --source-type exchange_calendar \
      --data-types exchange_calendar \
      --permission-status research_only \
      --allowed-uses backtest \
      --effective-from 2020-01-01T00:00:00+00:00 \
      --public-available-at 2024-01-01T08:00:00+00:00 \
      --system-ingested-at 2024-01-02T08:00:00+00:00 \
      --revision-recorded-at 2024-01-02T08:01:00+00:00 \
      --source-timezone Asia/Kolkata \
      --timestamp-semantics exchange_publication \
      --terms-reference ACTUAL_TERMS_REFERENCE \
      --licence-document-sha256 ACTUAL_64_CHARACTER_SHA256 \
      --review-reference ACTUAL_REVIEW_ID \
      --reviewed-by ACTUAL_REVIEWER_ID \
      --reviewed-at 2024-01-02T08:00:00+00:00

A single source registration may list multiple data types only when the reviewed terms and source actually cover each of them. Do not use one generic registration to imply rights that are not present in the document.

## Run the audit

EOD rows must already be ingested through the local canonical pipeline, with their raw source files archived and each EOD source registered for BACKTEST.

    quant-m2-data audit-coverage \
      --exchange NSE \
      --start-date 2025-01-01 \
      --end-date 2025-12-31 \
      --store-dir ./data/pit \
      --calendar-file ./evidence/nse-calendar-2025.csv \
      --calendar-source-id official-nse-calendar \
      --calendar-public-available-at 2024-12-15T10:00:00+00:00 \
      --calendar-grade verified_exchange \
      --universe-file ./evidence/nse-equity-universe-2025.csv \
      --universe-source-id official-nse-universe \
      --universe-public-available-at 2024-12-15T10:00:00+00:00 \
      --universe-grade verified_exchange \
      --knowledge-cutoff 2026-12-17T12:00:00+00:00 \
      --scope "NSE cash EQ universe including historical listings, suspensions and delistings" \
      --eod-source-grade nse_bhavcopy=verified_exchange \
      --attest-delisted-history-complete \
      --output ./artifacts/nse-coverage-2025.json

Repeat --eod-source-grade SOURCE_ID=GRADE for every EOD source_id in the queried range. If an EOD source is not graded, the audit is unverifiable. Grades are explicit operator/reviewer attestations; this software does not independently authenticate an exchange seal or licence.

--attest-delisted-history-complete records an operator attestation. It is not independent proof of delisted-history completeness. The report always sets survivorship_free_claim=false.

Exit code:

- 0: all source and data checks passed, grades are verified, and the delisted-history completeness attestation was supplied.
- 2: partial or unverifiable result, or an invalid audit request.

## Interpretation and limits

complete means complete only relative to the supplied calendar and universe files and the source/grade attestations. It does not prove that those files include every listed, suspended or delisted instrument. It does not verify corporate actions, adjusted-price factors, fundamentals, index membership, surveillance, benchmark total-return series, tax rules or redistribution rights beyond the source-registry review record.

Run the audit in manageable periods (for example, one calendar year) and retain each JSON report with its input file hashes, source registration revisions and exact code commit. Do not concatenate annual results or promote a table grade without reviewing all gaps and underlying files. Synthetic audit tests validate the code path only; no real exchange history is bundled or certified by this change.
