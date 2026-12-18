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

## Authorization before downloading

The downloader now checks the PIT `SourceRegistry` **before making any network
request**. The selected EOD source must be authorized for `eod_ohlcv`, and
the supplied explicit exchange calendar must independently be authorized for
`exchange_calendar`, for the requested use and system-replay permission
cutoff. An operator confirmation flag cannot substitute for either reviewed
permission record.

Register each source only after reviewing the actual product terms and
recording the real evidence. Use separate source IDs and document references
for the EOD product and the calendar. For example, the catalogue's NSE public
report entry is `nse:cm:public_reports:udiff_bhavcopy`; it remains
`not_acquired` in the catalogue and has no inherent backtest permission.
The following are command shapes, not permission grants:

~~~bash
# First register the selected EOD data product and session calendar using
# real document hashes, review references, reviewer IDs and timestamps.
quant-m2-data register-source \
  --store-dir state/pit \
  --source-id nse:cm:public_reports:udiff_bhavcopy \
  --provider-name "National Stock Exchange of India" \
  --source-type exchange_public_daily_report \
  --data-types eod_ohlcv \
  --permission-status research_only \
  --allowed-uses research,backtest \
  --effective-from ACTUAL_EFFECTIVE_FROM_ISO8601 \
  --public-available-at ACTUAL_PERMISSION_PUBLICATION_TIME_ISO8601 \
  --system-ingested-at ACTUAL_EVIDENCE_INGESTION_TIME_ISO8601 \
  --revision-recorded-at ACTUAL_REVISION_TIME_ISO8601 \
  --terms-reference ACTUAL_TERMS_REFERENCE \
  --licence-document-sha256 ACTUAL_REVIEWED_DOCUMENT_SHA256 \
  --review-reference ACTUAL_REVIEW_REFERENCE \
  --reviewed-by ACTUAL_REVIEWER_REFERENCE \
  --reviewed-at ACTUAL_REVIEW_TIME_ISO8601

# Register the exact calendar source separately with data type
# exchange_calendar and its own reviewed terms/evidence.
quant-m2-data register-source \
  --store-dir state/pit \
  --source-id ACTUAL_REGISTERED_CALENDAR_SOURCE_ID \
  --provider-name "ACTUAL_CALENDAR_PUBLISHER" \
  --source-type official_exchange_calendar \
  --data-types exchange_calendar \
  --permission-status research_only \
  --allowed-uses research,backtest \
  --effective-from ACTUAL_EFFECTIVE_FROM_ISO8601 \
  --public-available-at ACTUAL_PERMISSION_PUBLICATION_TIME_ISO8601 \
  --system-ingested-at ACTUAL_EVIDENCE_INGESTION_TIME_ISO8601 \
  --revision-recorded-at ACTUAL_REVISION_TIME_ISO8601 \
  --terms-reference ACTUAL_TERMS_REFERENCE \
  --licence-document-sha256 ACTUAL_REVIEWED_DOCUMENT_SHA256 \
  --review-reference ACTUAL_REVIEW_REFERENCE \
  --reviewed-by ACTUAL_REVIEWER_REFERENCE \
  --reviewed-at ACTUAL_REVIEW_TIME_ISO8601
~~~

The permission cutoff passed to the download command must be at or after the
reviewed permission revision's publication and system-ingestion timestamps.
The CLI records both authorization revision IDs in the download report.
It does not authenticate the legal document or prove that the operator's
interpretation of its terms is correct.

## Install and commands

~~~bash
python -m pip install -e ".[dev]"
quant-m2-data download-nse-range \
  --start-date 2024-01-01 \
  --end-date 2024-12-31 \
  --directory data/nse-bhavcopy \
  --store-dir state/pit \
  --source-id nse:cm:public_reports:udiff_bhavcopy \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --calendar-sessions-csv evidence/nse-sessions-2024.csv \
  --calendar-source-id ACTUAL_REGISTERED_CALENDAR_SOURCE_ID \
  --calendar-grade verified_official \
  --confirm-public-report-use \
  --output reports/nse-download.json

quant-m2-data ingest-local \
  --exchange NSE \
  --directory data/nse-bhavcopy \
  --start-date 2024-01-01 \
  --end-date 2024-12-31 \
  --store-dir state/pit \
  --source-id nse:cm:public_reports:udiff_bhavcopy \
  --license-tag "YOUR_SOURCE_TERMS_REFERENCE" \
  --confirm-authorized-use \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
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

## Effective-dated security master and PIT universe

A separate security-master CSV can populate effective-dated security identity
and listing/delisting history. Register the source as `security_master` in
the PIT source registry using real licence/review evidence first. The importer
requires that permission record to authorize the requested use at the supplied
cutoff and requires the operator's explicit `--confirm-authorized-use`
attestation. That flag is only an audit record; it does not validate the source
contract or file completeness.

The CSV must be UTF-8 and include these columns:

- Required: `exchange` (`NSE` or `BSE`), `symbol`, `effective_from` (ISO
  `YYYY-MM-DD`), and either a checksum-valid `isin` or a previously verified
  canonical `instrument_id`.
- Optional: `instrument_id`, `isin`, `issuer_id`, `series`,
  `listing_date`, `delisting_date`, `delisting_reason`,
  `public_available_at` (timezone-aware ISO-8601),
  `availability_uncertain` (`true/false`), `source_hash` (lowercase
  SHA-256), and `revision_reason`.

Blank or absent publication timestamps default to uncertain availability.
Do not set `availability_uncertain=false` without a defensible
`public_available_at`. The whole CSV is parsed before mutation, and its PIT
database writes are committed as one transaction; an invalid row rolls back
the batch. This does not independently verify the identity mapping, date
coverage or licence.

~~~bash
quant-m2-data ingest-security-master \
  --store-dir state/pit \
  --security-master-csv evidence/security-master-reviewed.csv \
  --source-id ACTUAL_REGISTERED_SECURITY_MASTER_SOURCE_ID \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --confirm-authorized-use \
  --output reports/security-master-import.json
~~~

After importing, export the point-in-time universe for a specific decision
date. Supply a complete explicit exchange-session calendar and a separately
registered calendar permission. The output CSV is an ordered, reviewed
candidate universe, not proof that all listed/delisted securities are present.

~~~bash
quant-m2-data export-pit-universe \
  --store-dir state/pit \
  --exchange NSE \
  --as-of-date 2025-01-10 \
  --knowledge-cutoff 2025-01-10T15:30:00+05:30 \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --mode historical_public \
  --use backtest \
  --allowed-series EQ \
  --minimum-listing-sessions 20 \
  --data-grade reconstructed \
  --calendar-sessions-csv evidence/nse-sessions.csv \
  --calendar-sessions-date-column session_date \
  --calendar-source-id ACTUAL_REGISTERED_CALENDAR_SOURCE_ID \
  --calendar-grade verified_official \
  --output data/universe/nse-instrument-ids.csv \
  --report-output reports/nse-universe-export.json
~~~

Use `--data-grade verified_exchange` only when the operator can support
that evidence grade; the extra confirmation flag is an attestation, not
independent verification. Review the report's exclusions, permission
revision IDs, unresolved identities and session calendar before using the
export for materialization.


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

## Row-level OHLCV validation

Both NSE (legacy and UDiFF) and BSE CSV parsers now apply the same strict
cash-equity invariants before emitting raw observations. Non-finite/negative
values, non-positive OHLC prices, impossible high/low bounds, mismatched
zero-volume/zero-turnover pairs, invalid trade counts and impossible delivery
quantity/percentage values become structured parse errors. The parser never
clamps, imputes or repairs a row. Valid zero-volume/zero-turnover rows remain
representable when the reported OHLC values are positive and internally
consistent. Review parse-error counts and source coverage before any
materialization; this validation is a sanity filter, not exchange-level
verification or proof of completeness.

## Gate before forecasts or paper trading

The local import command is not a forecast producer. It does not create a
survivorship-safe universe or return panel by itself. Before any paper cycle,
separately verify official session coverage, identity and delisting history,
corporate-action factors, public/ingestion timestamps, licensed source rights,
quality exceptions, sector taxonomy and tax estimates. Only an independently
trained and chronologically calibrated forecast can satisfy the paper-bot
forecast gate. Unknown or incomplete evidence must remain ineligible.

## PIT market restrictions and sector classifications

### Normalized per-instrument/session restrictions

The paper broker already has a fail-closed `MarketExecutionRestrictions` contract, but an execution restriction is not inferred from an ASM/GSM/ESM label. A vendor adapter or independent reviewer must translate the applicable exchange circular into explicit `market_status`, `buy_allowed` and `sell_allowed` fields. Retain the circular reference, public-availability timestamp, price bands and auction-only flag.

Register the source with data type `market_restrictions`, explicit `backtest` use and the actual reviewed agreement before importing. The normalized CSV schema is:

- Required: `instrument_id`, `trade_date`, `market_status` (`OPEN`, `CLOSED`, `SUSPENDED`, `UNKNOWN`), `buy_allowed`, `sell_allowed`, `source_ref`, `public_available_at` and `system_ingested_at`.
- Optional: `lower_price_band`, `upper_price_band`, `auction_only` and `surveillance_code`.

`system_ingested_at` is preserved as the source/vendor ingestion timestamp; the importer separately records its own local PIT ingestion clock. The CSV may contain multiple instruments and sessions. Repeated instrument IDs on different dates are expected; duplicate instrument/session pairs are rejected. Every instrument/date must resolve to the selected exchange in the PIT security master. Each revision is keyed by instrument plus trade date so a missing session cannot inherit yesterday's restrictions.

~~~bash
quant-m2-data ingest-market-restrictions \
  --store-dir state/pit \
  --exchange NSE \
  --restrictions-csv evidence/nse-restrictions-normalized.csv \
  --source-id ACTUAL_REGISTERED_RESTRICTIONS_SOURCE_ID \
  --start-date 2021-12-01 \
  --end-date 2026-11-30 \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --confirm-authorized-use \
  --output reports/nse-restrictions-import.json
~~~

The output is a source-hash/revision manifest, not a coverage certification. Audit restrictions against all expected sessions and the underlying dated exchange circulars before using them for historical execution. Missing dates remain missing; no `OPEN` default is generated.

### Effective-dated issuer-sector classifications

Security records already link to issuer IDs, and `PITSecurityMaster` can resolve the issuer's sector as of a chosen effective date and knowledge cutoff. This command appends the issuer side of that PIT relationship. It requires previously verified issuer IDs; it does not invent issuer-to-security mappings.

The UTF-8 CSV requires `issuer_id`, `legal_name`, `sector` and `effective_from` (`YYYY-MM-DD`). Optional fields are `public_available_at` (timezone-aware ISO-8601), `availability_uncertain` (`true/false`) and `source_hash`. Blank/uncertain publication timestamps remain ineligible for strict historical-public use.

Register a source with data type `sector_classification` and explicit reviewed backtest rights before ingestion:

~~~bash
quant-m2-data ingest-sector-classifications \
  --store-dir state/pit \
  --classifications-csv evidence/issuer-sectors-reviewed.csv \
  --source-id ACTUAL_REGISTERED_SECTOR_SOURCE_ID \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --confirm-authorized-use \
  --output reports/sector-import.json
~~~

The sector lookup uses the security's PIT issuer link and the issuer-sector revision at the requested effective/knowledge times. Coverage, taxonomy changes and source timestamps still require independent reconciliation. The small in-code `SectorMap` seed is not a substitute for historical sector evidence.
### Timestamped historical quote snapshots and PIT market-input enrichment

The normalized historical-quote CSV requires: `instrument_id`, `exchange`, `symbol`, `timestamp`, `last_price`, `bid`, `ask`, `volume`, `volatility`, `tick_size`, `source_ref`, `public_available_at` and `system_ingested_at`. The parser validates timezone-aware clocks, exchange/PIT security identity, positive/tick-aligned prices, uncrossed bid/ask and date coverage. Optional `bid_size` and `ask_size` preserve displayed top-of-book quantities. `average_daily_volume` is accepted only with a separate `--adv-source-id` whose source permission explicitly covers `derived_volume_adv`.

Register the quote provider with `historical_quotes` plus explicit backtest rights. Register a separate ADV provider if ADV is included. The command stores each (instrument, timestamp) as an immutable PIT revision and archives the input bytes by SHA-256:

~~~bash
quant-m2-data ingest-historical-quotes \
  --store-dir state/pit \
  --exchange NSE \
  --quotes-csv evidence/nse-best-quote-snapshots.csv \
  --source-id ACTUAL_REGISTERED_HISTORICAL_QUOTES_SOURCE_ID \
  --start-date 2021-12-01 \
  --end-date 2026-11-30 \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --confirm-authorized-use \
  --output reports/historical-quotes-import.json
~~~

To attach the exact PIT quote, restrictions and issuer sector for each selected instrument at a particular decision cutoff, prepare a `paper_session_market_inputs` JSON with `paper_cycle.as_of`, `paper_cycle.exchange` and the target quote `security_id` values. The enrichment command resolves the most recent quote and restrictions available by that cutoff, checks all source permissions and issuer-linked sector history, and writes a new file without modifying the original:

~~~bash
quant-m2-data enrich-pit-market-input \
  --store-dir state/pit \
  --market-input prepared/market-input-2025-01-10.json \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --output prepared/market-input-2025-01-10-pit-enriched.json
~~~

The enrichment manifest records quote, restriction, sector and permission revision IDs plus source IDs and hashes. It rejects missing/stale/future/unavailable quote and restriction revisions, uncertain sector evidence, symbol/exchange identity conflicts and missing permissions. It deliberately does not produce forecasts, return panels, benchmark TRI or tax assumptions; those remain separate required sources for `quant-m2-assemble-backtest`.
### Aligned PIT total-return panel and cash-return series

The return panel is a separate source family from EOD closes. Prepare two normalized UTF-8 CSVs: an asset-return grid and a session-level cash-return series. Asset returns must be explicit simple returns derived using the source-approved corporate-action/total-return methodology; a raw close-to-close return that omits dividends, splits or other distributions is not equivalent to a total-return series. Never replace missing returns with zero.

The asset CSV requires `session_date`, `instrument_id`, `simple_return`, `public_available_at`, `vendor_available_at` and `source_ref`. It must have exactly one row for every instrument in the supplied instrument-ID file on every official exchange session in the range. The cash CSV requires `session_date`, `cash_return`, both availability timestamps and `source_ref`, with exactly the same dates as the asset panel. Both simple-return series must be finite and greater than -100%.

Register three separate source IDs with explicit `backtest` permission: `historical_return_panel`, `cash_rate` and `exchange_calendar`. The calendar must be an explicit complete `VERIFIED_OFFICIAL` session CSV; the importer rejects any missing or unexpected session. Every asset instrument must resolve to the chosen exchange in the PIT security master for each effective session.

~~~bash
quant-m2-data ingest-pit-return-panel \
  --store-dir state/pit \
  --exchange NSE \
  --instrument-ids-file data/universe/instrument-ids.csv \
  --returns-csv evidence/nse-adjusted-total-returns.csv \
  --cash-returns-csv evidence/cash-return-series.csv \
  --return-source-id ACTUAL_REGISTERED_TOTAL_RETURN_SOURCE_ID \
  --cash-source-id ACTUAL_REGISTERED_CASH_RETURN_SOURCE_ID \
  --start-date 2021-12-01 \
  --end-date 2026-11-30 \
  --calendar-sessions-csv evidence/nse-sessions.csv \
  --calendar-source-id ACTUAL_REGISTERED_CALENDAR_SOURCE_ID \
  --calendar-grade verified_official \
  --cutoff-at 2026-11-30T23:59:00+05:30 \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --confirm-authorized-use \
  --output reports/nse-pit-return-panel.json
~~~

The output includes a `PITHistoricalReturnPanel` JSON bundle with a content fingerprint, asset/cash file hashes, source permission revision IDs and per-session availability clocks. It is still a source-backed input requiring independent total-return methodology and universe/calendar reconciliation; successful ingestion is not a profitability or completeness finding.

Attach this aligned panel while enriching a session market-input file by adding `--return-panel-json reports/nse-pit-return-panel.json` to `enrich-pit-market-input`. The panel cutoff and complete instrument universe must match the session decision cutoff and quote universe exactly.
### NIFTY 500 TRI and investable-universe benchmark returns

Benchmark returns are separate from security returns and cash returns. The NIFTY 500 reference must use the Total Return Index, not the price-return index. The investable-universe benchmark must have its own pre-registered definition of eligible constituents, weights, rebalance timing, cash treatment and corporate-action methodology. It must not be reverse-engineered from the strategy's hindsight-selected holdings.

The normalized benchmark CSV requires `session_date`, `benchmark_level`, `previous_session_date`, `previous_benchmark_level`, `public_available_at`, `vendor_available_at` and `source_ref`. The importer computes `simple_return = benchmark_level / previous_benchmark_level - 1`; it checks the previous-session date against a complete official calendar and checks that each prior level equals the preceding session's level. The supplied calendar must include one exchange session before `--start-date` for the first daily return.

Register the benchmark source with type `benchmark_tri` for NIFTY 500 TRI or `universe_benchmark` for the separately defined investable-universe comparator. Also register the explicit `exchange_calendar` source:

~~~bash
quant-m2-data ingest-benchmark-returns \
  --store-dir state/pit \
  --exchange NSE \
  --benchmark-kind nifty_500_tri \
  --benchmark-csv evidence/nifty-500-tri-levels.csv \
  --source-id ACTUAL_REGISTERED_NIFTY_500_TRI_SOURCE_ID \
  --start-date 2021-12-01 \
  --end-date 2026-11-30 \
  --calendar-sessions-csv evidence/nse-sessions-with-prior-session.csv \
  --calendar-source-id ACTUAL_REGISTERED_CALENDAR_SOURCE_ID \
  --calendar-grade verified_official \
  --cutoff-at 2026-11-30T23:59:00+05:30 \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --confirm-authorized-use \
  --output reports/nifty-500-tri-import.json
~~~

Repeat with `--benchmark-kind investable_universe`, its separately registered source ID and the same pre-registered session methodology to import the investable-universe series. Both returns are attached during session enrichment by passing both source IDs:

~~~bash
quant-m2-data enrich-pit-market-input \
  --store-dir state/pit \
  --market-input prepared/market-input-2025-01-10.json \
  --permission-cutoff ACTUAL_REVIEWED_PERMISSION_CUTOFF_ISO8601 \
  --use backtest \
  --nifty-500-tri-source-id ACTUAL_REGISTERED_NIFTY_500_TRI_SOURCE_ID \
  --investable-universe-source-id ACTUAL_REGISTERED_INVESTABLE_BENCHMARK_SOURCE_ID \
  --output prepared/market-input-2025-01-10-enriched.json
~~~

The enrichment step requires both benchmark revisions to exist and to have been public and vendor-available by the decision cutoff. It writes `nifty_500_tri_return`, `nifty_500_tri_source_ref`, `investable_universe_return` and `investable_universe_source_ref` into `backtest_metadata`, exactly as required by the canonical backtest input contract. It also records the benchmark and calendar revision IDs/hashes. Missing benchmark sessions remain blockers; they are never carried forward or assigned zero.