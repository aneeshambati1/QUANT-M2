# Local NSE/BSE EOD ingestion

The data CLI supports operator-supplied NSE/BSE files and an optional
NSE public-report downloader. It does not certify licences, infer an official
exchange calendar, promote source grades, construct adjusted prices, train
forecasts, or authorize trades. BSE acquisition remains operator-supplied.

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
