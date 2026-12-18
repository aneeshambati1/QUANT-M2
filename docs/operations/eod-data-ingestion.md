# Local NSE/BSE EOD ingestion

The data CLI supports operator-supplied NSE/BSE files and an optional
NSE public-report downloader. It does not certify licences, infer an official
exchange calendar, promote source grades, construct adjusted prices, train
forecasts, or authorize trades. BSE acquisition remains operator-supplied.

**Permission gate:** do not start a multi-year or automated acquisition run
until the exact data product, date range, fields, retention and permitted
internal research/backtest use have been checked against written exchange or
vendor terms. The presence of a public report download is not a blanket
research, scraping, storage or redistribution licence. See
[real historical data acquisition](real-data-acquisition.md) and
`configs/data_source_catalog.json` before choosing an acquisition route.

The NSE daily report page lists the CM-UDiFF Common Bhavcopy Final ZIP as the
current cash-market report and marks the old CM Bhavcopy CSV formats
discontinued from 8 July 2024. The downloader supports legacy pre-transition
archives and UDiFF final ZIP names. It does not retrieve NSE's paid binary EOD
product, historical order/trade data, quote snapshots, corporate actions,
NIFTY index subscriptions or BSE data products.

## Install and commands

~~~bash
python -m pip install -e ".[dev]"
quant-m2-data download-nse-range \
  --start-date 2024-01-01 \
  --end-date 2024-12-31 \
  --directory data/nse-bhavcopy \
  --calendar-sessions-csv evidence/nse-sessions-2024.csv \
  --calendar-source-id nse-sessions-2024 \
  --calendar-grade verified_official \
  --confirm-public-report-use \
  --output reports/nse-download.json

quant-m2-data ingest-local \
  --exchange NSE \
  --directory data/nse-bhavcopy \
  --start-date 2024-01-01 \
  --end-date 2024-12-31 \
  --store-dir state/pit \
  --license-tag "YOUR_SOURCE_TERMS_REFERENCE" \
  --confirm-authorized-use \
  --output reports/nse-ingestion.json

quant-m2-data ingest-local \
  --exchange BSE \
  --directory data/bse-bhavcopy \
  --start-date 2024-01-01 \
  --end-date 2024-12-31 \
  --store-dir state/pit \
  --license-tag "YOUR_SOURCE_TERMS_REFERENCE" \
  --confirm-authorized-use \
  --output reports/bse-ingestion.json

quant-m2-data coverage --store-dir state/pit
quant-m2-data runs --store-dir state/pit
~~~

The downloader requires a CSV of actual exchange sessions with a single
\`session_date\` column. Include special Saturday/Sunday sessions and omit
non-trading dates; weekday-plus-holidays approximations are not accepted for
strict historical acquisition. It retains the original ZIP/raw response and
the extracted CSV, with separate SHA-256 digests. Cloud-network blocks remain
explicit failures and are never filled with fabricated observations.

The local importer accepts CSV files whose dates are encoded in the supported
NSE/BSE filename formats. It preserves the raw file bytes and SHA-256 hash,
records parser and licence labels, checks requested versus internal trade date,
quarantines mismatches, and writes observations to the canonical PIT store
only through the existing exchange parser and identity resolver.

The authorization flag is an operator attestation, not a legal review or
technical verification of source terms. The licence tag is only a recorded
label. The tool never sets a table's source grade to verified based on these
flags. Public availability for EOD data may remain a conservative estimate.

Before ingesting a backtest source, register the actual agreement/undertaking
and review evidence in the PIT source registry. Example (replace all values
with the exact signed terms and recorded timestamps; never use the placeholders):

~~~bash
quant-m2-data register-source \\
  --store-dir state/pit \\
  --source-id nse:cm:licensed-eod:agreement-REF \\
  --provider-name "NSE Data & Analytics" \\
  --source-type licensed_exchange_market_data \\
  --data-types eod_ohlcv,traded_quantity,traded_value \\
  --permission-status research_only \\
  --allowed-uses research,backtest \\
  --effective-from 2026-12-01T00:00:00+05:30 \\
  --public-available-at 2026-12-01T00:00:00+05:30 \\
  --system-ingested-at 2026-12-18T10:00:00+05:30 \\
  --revision-recorded-at 2026-12-18T10:05:00+05:30 \\
  --terms-reference "signed-agreement:REF" \\
  --licence-document-sha256 REPLACE_WITH_SIGNED_DOCUMENT_SHA256 \\
  --review-reference "independent-review:REF" \\
  --reviewed-by "REVIEWER_REFERENCE" \\
  --reviewed-at 2026-12-18T09:55:00+05:30
~~~

This records the evidence supplied by the operator; it does not authenticate
the document, reviewer or legal conclusion. Do not mark a source verified,
research-only or backtest-allowed based only on the public page, tariff line,
a self-entered label or the `--confirm-authorized-use` flag. The registry
requires actual licence-document and review references before an authorization
can be returned.
The optional publication-evidence CSV must be backed by actual publisher/source
evidence; an operator-entered timestamp is not independent proof of publication
time or licence rights.

A non-zero exit code means the import is incomplete, empty, quarantined, or
requires review. Inspect the JSON report and coverage output before using any
resulting facts. Unresolved ISIN/security identities remain unresolved. No
zero prices, ticker-derived IDs, missing sessions, or calendar holidays are
synthesized.

## Gate before forecasts or paper trading

The local import command is not a forecast producer. It does not create a
survivorship-safe universe or return panel by itself. Before any paper cycle,
separately verify official session coverage, identity and delisting history,
corporate-action factors, public/ingestion timestamps, licensed source rights,
quality exceptions, sector taxonomy and tax estimates. Only an independently
trained and chronologically calibrated forecast can satisfy the paper-bot
forecast gate. Unknown or incomplete evidence must remain ineligible.
