# Canonical historical simulation

The canonical runner executes the same decision stack as the paper bot:
CanonicalEngineBacktester -> PaperTradingBot -> scenario generation and
forecast conditioning -> portfolio optimizer -> RiskAuthority -> PaperBroker
-> accounting and a per-trial execution journal.

For a genuine experiment, use the source permissions, acquisition sequence,
official routes and field-specific limitations in
[real historical data acquisition](real-data-acquisition.md). Populate
`configs/historical_experiment_intake.template.json` and keep its readiness
gates false until actual source documents, archives and validation reports
exist. A green synthetic regression suite does not clear these data gates.

It is intentionally separate from the older BacktestRunner and the
synthetic-only SimulationHarness. Do not use those legacy paths as canonical
historical performance evidence.

## Run command

~~~bash
python -m pip install -e ".[dev]"
quant-m2-backtest \
  --bundle data/historical-sessions.json \
  --bot-config configs/paper_bot.yaml \
  --trial-ledger artifacts/historical/trials.sqlite \
  --journal-dir artifacts/historical/execution_journals \
  --output reports/historical-backtest.json
~~~

The command validates a prepared JSON bundle, requires ADV for every security,
checks the supplied exchange calendar and a complete consecutive sequence of
decision sessions, all return-observation dates and gap-free return history
against the exchange calendar, and the configured minimum history. It checks
quote/forecast freshness and forecast allocation eligibility before opening
the trial ledger. It creates a reproducibility manifest and executes the
pre-registered AUM x cost grid. Each grid cell is appended to the durable
SQLite trial ledger before execution and receives its own paper execution
journal. The report stores the exact input bundle SHA-256 and ledger
fingerprint.

The AUM grid requires two or more unique positive values. Cost multipliers
must include 1x, 2x and 3x. The pre-registration trial budget must include
these combinations and previous trials already in that ledger. Use a separate
ledger for a new independent experiment; never delete failed trials to make
the trial budget or multiple-testing count look better.

## Input contract

This input is a prepared-session contract, not a raw NSE/BSE bhavcopy
contract. Every session contains:

- paper_cycle: schema-version-1 paper inputs (quotes, forecasts, PIT return
  panel, sectors, tax-on-sale estimates, and optional market state). Every
  quote must include a source-hashed market-restriction snapshot for the same
  session, published and system-ingested no later than the decision cutoff.
  Every quoted security must have an explicit per-security tax-on-sale rate;
  an explicit zero is allowed, silently omitted tax is not.
- backtest_metadata: benchmark returns and source references, tax metadata,
  data snapshot IDs, coverage grade and delisted-security count.

### Optional regime-to-strategy entry routing

A prepared session may add `backtest_metadata.strategy_routing`. When this
object is present, the canonical runner applies the versioned
`regime-strategy-router-v1` policy before any new position is considered.
The paper bot still receives the full quote universe, the full calibrated
forecast universe and the full PIT return panel so scenario generation,
incumbent marking and risk checks are not weakened. The selected family's
point-in-time discovery signals only define which non-held instruments may
be opened. Existing holdings remain in the optimizer for hold/reduce
decisions, but an incumbent outside the selected family cannot be increased
by that session's route. Watch-only and hold-only routes give an empty new
entry universe.

The optional object has this shape:

~~~json
{
  "strategy_routing": {
    "schema_version": 1,
    "aggregate_market_state": {
      "as_of": "2025-01-10",
      "regime": "trending_up",
      "advance_decline_ratio": 0.65,
      "pct_above_50dma": 0.65,
      "pct_above_200dma": 0.55,
      "median_realized_vol_20d": 0.20,
      "vol_regime_percentile": 0.50,
      "cross_sectional_return_std_20d": 0.05,
      "universe_median_return_60d": 0.04,
      "n_securities": 30,
      "data_quality_flag": "ok"
    },
    "knowledge_cutoff": "2025-01-10T15:00:00+05:30",
    "source_ref": "reviewed-pit-aggregate-market-state-source",
    "source_sha256": "64-character-lowercase-sha256-of-the-state-input-source",
    "discovery_signals": [
      {
        "signal_id": "00000000-0000-0000-0000-000000000101",
        "security_id": "00000000-0000-0000-0000-000000000001",
        "family_name": "momentum_cross_sectional",
        "signal_date": "2025-01-10",
        "signal_strength": "moderate",
        "thesis": "PIT momentum family candidate",
        "supporting_evidence": ["source-backed PIT evidence"],
        "contradicting_evidence": ["documented counter-evidence"],
        "bear_case": "Momentum may reverse.",
        "estimated_edge": null,
        "confidence_score": null,
        "expected_horizon": "short_term",
        "executability_notes": "",
        "circuit_risk": false,
        "liquidity_assessment": "",
        "causal_source_type": "price_pattern",
        "causal_entity_id": "EXAMPLE",
        "causal_event_date": null,
        "raw_features": {}
      }
    ]
  }
}
~~~

The state must match the exact session date; its timezone-aware knowledge
cutoff must be no later than both the PIT return-panel cutoff and the
decision timestamp; the source reference and lowercase SHA-256 are mandatory.
Every discovery signal must be from that exact session and reference an
instrument already present in the full quote/forecast/return-panel universe.
Unknown, sparse, under-20-security, stale, or unmapped states fail closed.
Duplicate signal IDs and duplicate family/instrument rows are rejected.
Omitting `strategy_routing` preserves the legacy all-forecast candidate path;
including it with an empty signal list explicitly means no new entries.

This is an entry-selection layer, not a new return-forecast model. Discovery
families determine eligible instruments; the independently calibrated
`DistributionalForecast` still supplies the return distribution used for
scenario conditioning and portfolio/risk optimization. A discovery rank,
signal strength, `estimated_edge` or confidence field is never converted
into forecast quantiles or a probability. Family-specific predictive models
would require separate training samples, residual calibration windows and
reviewer approvals, and are not claimed by this integration.

The market-state calculation and discovery-family scans are prepared inputs;
the canonical CLI validates their timestamps, schema, IDs and provenance
fields but does not run the raw discovery families itself or authenticate the
source's licence. The existing bundle assembly command preserves this object
inside `backtest_metadata` and the canonical session hashes the complete
state/signals/route in its decision-input digest and per-trial manifest.

The top-level document also includes an experiment manifest, pre-registration,
exchange calendar, AUM levels, cost multipliers and sessions. The calendar
SHA-256 is computed from the compact canonical UTF-8 JSON array of ordered ISO
session dates; this checks the supplied date array's integrity, not its official
source. The experiment code version must be the exact 40-character lowercase
Git commit SHA. Decimal amounts/returns should be strings.

~~~json
{
  "schema_version": 1,
  "experiment": {
    "experiment_name": "baseline-v1",
    "code_version": "EXACT_GIT_COMMIT_SHA",
    "data_snapshot_id": "reviewed-data-snapshot-id",
    "dependencies": {"python": "3.11"},
    "parameters": {},
    "random_seeds": {"scenario": 0},
    "model_versions": {"forecast": "model-version"},
    "cost_assumptions": {},
    "tax_assumptions": {},
    "execution_assumptions": {},
    "hypothesis": "A pre-specified, falsifiable hypothesis.",
    "notes": "Reproduction context."
  },
  "pre_registration": {
    "minimum_net_excess_return": "0.02",
    "maximum_drawdown": "0.20",
    "trial_budget": 6,
    "kill_rule": "Stop below 2% net excess return or above 20% drawdown.",
    "benchmark_id": "NIFTY_500_TRI"
  },
  "exchange_calendar": {
    "source_ref": "reviewed-exchange-calendar",
    "grade": "VERIFIED_OR_OPERATOR_REVIEWED",
    "sha256": "SHA256_OF_CANONICAL_COMPACT_JSON_ARRAY_OF_SESSION_DATES",
    "sessions": ["2025-01-10", "2025-01-13"]
  },
  "aum_levels": ["1000000", "2000000"],
  "cost_multipliers": ["1", "2", "3"],
  "sessions": [
    {
      "paper_cycle": {
        "schema_version": 1,
        "exchange": "NSE",
        "as_of": "2025-01-10T15:30:00+05:30",
        "quotes": [
          {
            "security_id": "00000000-0000-0000-0000-000000000001",
            "symbol": "EXAMPLE",
            "exchange": "NSE",
            "timestamp": "2025-01-10T15:29:00+05:30",
            "last_price": "100.00",
            "bid": "99.95",
            "ask": "100.05",
            "volume": 100000,
            "average_daily_volume": "150000",
            "volatility": "0.02",
            "tick_size": "0.05",
            "market_restrictions": {
              "trade_date": "2025-01-10",
              "market_status": "NORMAL",
              "buy_allowed": true,
              "sell_allowed": true,
              "source_ref": "reviewed-market-restrictions",
              "source_sha256": "64_CHARACTER_SHA256_OF_THE_SOURCE_FILE",
              "public_available_at": "2025-01-10T15:00:00+05:30",
              "system_ingested_at": "2025-01-10T15:01:00+05:30",
              "auction_only": false
            }
          }
        ],
        "forecasts": ["...full schema-version-1 DistributionalForecast objects..."],
        "return_panel": {
          "snapshot_id": "00000000-0000-0000-0000-000000000002",
          "cutoff_at": "2025-01-10T15:00:00+05:30",
          "provenance_ref": "reviewed-return-archive",
          "instrument_ids": ["00000000-0000-0000-0000-000000000001"],
          "observations": [
            {
              "session_date": "2025-01-09",
              "cash_return": "0",
              "instrument_returns": {
                "00000000-0000-0000-0000-000000000001": "0.01"
              },
              "available_at": "2025-01-09T18:00:00+05:30"
            }
          ]
        },
        "market_state_axes": null,
        "sectors": {
          "00000000-0000-0000-0000-000000000001": "INDUSTRIALS"
        },
        "tax_cost_rate_on_sales": {}
      },
      "backtest_metadata": {
        "tax_estimate_source_ref": "reviewed-tax-estimate-ref",
        "tax_policy_grade": "REVIEWED_OR_EXPLICITLY_UNVERIFIED",
        "data_snapshot_id": "session-data-snapshot",
        "market_snapshot_id": "session-market-snapshot",
        "market_provenance_ref": "market-source-reference",
        "coverage_grade": "source-backed-coverage-grade",
        "delisted_security_count": 0,
        "cash_return_label": "ZERO_YIELD_IDLE_CASH",
        "nifty_500_tri_return": "0.01",
        "nifty_500_tri_source_ref": "nifty-500-tri-source",
        "investable_universe_return": "0.008",
        "investable_universe_source_ref": "investable-universe-source"
      }
    }
  ]
}
~~~

The example shows one of at least two required sessions and abbreviates the
return history. A runnable file's exchange calendar must cover the full
lookback plus every decision session. It contains every decision session in a
consecutive slice of that calendar, full quote/forecast/return coverage on every session,
source-backed ADV and dated market restrictions, explicit tax estimates for
every instrument, timestamped return rows across at least the configured
minimum history (252 by default), and all required metadata. Same-day quotes, restrictions and
forecasts must have publication/ingestion timestamps no later than the
decision cutoff. The hash and grade are provenance fields, not independent
proof that a supplied calendar is official or complete.

## Official Indian exchange data access notes

These are source-discovery notes, not a legal opinion or a grant of data rights.

- NSE's current [All Reports](https://www.nseindia.com/all-reports) page lists
  the CM-UDiFF Common Bhavcopy Final (ZIP). The old CM Bhavcopy CSV and Common
  Bhavcopy CSV were discontinued from 8 July 2024; the NSE provider supports
  both legacy and UDiFF parser formats.
- NSE's July 2025 [Data List Under the NSE Data Sharing Policy for Research
  and Analysis](https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Data%20list%20under%20NSE%20Data%20Sharing%20Policy%20for%20Research%20and%20Analysis_20250728.pdf)
  lists public daily reports including bhavcopy and security-wise OHLC/turnover.
  It separately classifies voluminous historical EOD data and corporate data
  over 2 GB as chargeable.
- SEBI Circular 2024/178 describes the 2 GB/year no-extra-computation research
  request route as a facility for accredited academic institutions' research
  and publications; it expressly excludes data shared with vendors for
  commercial purposes. Do not assume QUANT-M2's intended personal/proprietary
  trading use qualifies for that research allocation.
- SEBI's 2022 market-data circular says regulator-mandated public disclosures
  should be free to view/download and usable for value addition, while
  chargeable data should be identified. That does not turn every bulk historical
  archive, reference master, or commercial data product into free data.
- BSE's February 2025 [domestic tariff sheet](https://www.bseindia.com/downloads1/Information_Products_Pricing_Sheet.pdf)
  lists paid EOD Bhavcopy and historical OHLC products (the published sheet
  shows INR 35,000/year and INR 75,000/year respectively, before taxes).
  Confirm current terms and prices with BSE before acquiring or using them.

For a budget-constrained first historical study, prefer a narrow NSE-only
research slice from publicly available daily reports, preserve every original
file and its hash, and mark source permissions for the exact intended use.
Do not silently substitute BSE prices, assume BSE-exclusive securities are
covered, or label the full Indian market complete. No paid data has been
purchased or downloaded by this work.

## Raw EOD to PIT feature preparation

The canonical raw-data layer has an operator-driven path into adjusted
bars and per-session point-in-time features. NSE and BSE public-report
downloaders are available as optional acquisition steps. Downloading does not
register source permissions, verify licence rights, or ingest data.

### 0. Download NSE daily reports (optional)

The downloader uses the NSE archive endpoints and requires an explicit
\`session_date\` CSV listing actual exchange sessions, including special weekend
sessions. It retains the original ZIP/raw response and extracted CSV and
records SHA-256 digests. A weekday-plus-holidays approximation is not accepted
for strict acquisition. It does not register source permissions or ingest data.

~~~bash
quant-m2-data download-nse-range \
  --start-date 2024-01-01 \
  --end-date 2024-03-31 \
  --directory data/nse_bhavcopy \
  --calendar-sessions-csv data/nse-sessions-2024.csv \
  --calendar-source-id nse-calendar-2024 \
  --calendar-grade verified_official \
  --confirm-public-report-use \
  --output reports/nse-download.json
~~~

The confirmation flag is an operator attestation, not a licence or independent
rights check. NSE may block automated downloads from cloud IPs; failed dates
are reported and never filled with fabricated rows. Keep the original
`archives/` directory with the extracted CSVs for audit.

### 0B. Download BSE UDiFF equity reports (optional)

Use the BSE downloader only with an explicit BSE exchange-session CSV and
source-registry permission for the exact data product. The downloader writes
the current BSE UDiFF equity filename and retains the original response bytes
in a content-addressed `archives/` subdirectory.

```bash
quant-m2-data download-bse-range \\
  --start-date 2026-12-01 \
  --end-date 2026-12-18 \
  --directory data/bse_bhavcopy \
  --store-dir data/pit \
  --calendar-sessions-csv data/bse-sessions.csv \
  --calendar-source-id bse-calendar-2026 \
  --source-id bse:cm:public_reports:udiff_bhavcopy \
  --permission-cutoff 2026-12-18T01:00:00+00:00 \
  --use backtest \
  --confirm-public-report-use \
  --output reports/bse-download.json
```

The example is a command template, not a claim that its source permission is
already registered. The source and calendar permissions must be registered
and reviewed first. The confirmation flag is only an operator attestation.
BSE responses may deny automated access; failed dates remain explicit. The
downloader checks UDiFF headers and the internal `TradDt` value against the
requested session before writing the CSV. It does not backfill missing dates,
infer a calendar, or establish permission to archive or backtest on the data.

### 1. Ingest EOD with publication evidence

Register the exact source for `eod_ohlcv` and `backtest` use first. For each
file date, the optional publication-evidence CSV has exactly these columns:

~~~csv
trade_date,public_available_at
2024-01-02,2024-01-02T19:00:00+05:30
2024-01-03,2024-01-03T19:00:00+05:30
~~~

Then run the local importer:

~~~bash
quant-m2-data ingest-local \
  --exchange NSE \
  --directory data/nse_bhavcopy \
  --start-date 2024-01-02 \
  --end-date 2024-01-03 \
  --store-dir data/pit \
  --license-tag OPERATOR_SUPPLIED \
  --confirm-authorized-use \
  --permission-cutoff 2026-12-18T01:00:00+00:00 \
  --use backtest \
  --publication-evidence-csv data/nse-publication-evidence.csv \
  --output reports/nse-ingestion.json
~~~

The evidence CSV is raw-archived and its SHA-256 is attached to each EOD row.
Rows without a dated evidence entry stay `availability_uncertain=true`.
Without the evidence CSV, the provider's 19:00 IST default is a conservative
approximation and cannot be used in `historical_public` materialization.
The file's content hash and operator-supplied timestamp do not independently
prove that the source is authentic or that redistribution/backtest rights exist.

### 2. Ingest corporate-action revisions

Register a separate source for `corporate_actions` and `backtest` use. The
operator-supplied JSON file must be a non-empty array. Each item identifies
the canonical instrument UUID, action ID and revision, source URL, source
timestamps, action type and terms. A 2:1 split uses
`ratio_numerator=2`, `ratio_denominator=1`. Publication certainty defaults
to uncertain; explicitly setting `availability_uncertain: false` opts into
historical-public use and should only be done when the supplied source record
supports that timestamp.

~~~bash
quant-m2-data ingest-corporate-actions \
  --store-dir data/pit \
  --exchange NSE \
  --source-id nse_corporate_actions \
  --actions-json data/corporate-actions.json \
  --permission-cutoff 2026-12-18T01:00:00+00:00 \
  --use backtest \
  --output reports/corporate-action-ingestion.json
~~~

Action revisions are persisted immutably. Source permission is re-authorized
when the PIT timeline is loaded for materialization. Split/bonus adjustments
are supported. Dividend/rights adjustment requires the previous exchange
session's raw close. Merger/demerger continuity is rejected until successor
series and valuation handling is implemented; it is not guessed.

### 3. Materialize one instrument's PIT features

Provide an explicit exchange-session CSV with a `session_date` column covering the full requested interval. It must list every actual trading session, including special Saturday/Sunday sessions, and omit all non-trading dates:

~~~csv
session_date
2023-01-02
2023-01-03
2023-01-04
...
2024-01-02
~~~

Do not generate this file by subtracting a holiday list from weekdays and then label it official. The file source and completeness need independent review.

For a reviewed, explicit instrument-ID universe, use the batch command
below. It executes the same per-instrument PIT materializer, appends successful
feature revisions, and emits one result per requested instrument. A partial
return code is expected when an instrument lacks the required history; missing
rows are not fabricated and the output identifies each failure.

~~~bash
quant-m2-data materialize-features-batch \
  --store-dir data/pit \
  --exchange NSE \
  --instrument-ids-file data/pit-universe.csv \
  --series EQ \
  --currency INR \
  --start-date 2023-01-02 \
  --as-of-date 2024-01-02 \
  --decision-cutoff 2024-01-02T20:00:00+05:30 \
  --permission-cutoff 2026-12-18T01:00:00+00:00 \
  --mode historical_public \
  --use backtest \
  --calendar-sessions-csv data/nse-sessions-2023-2024.csv \
  --calendar-source-id nse_calendar_2024 \
  --calendar-grade verified_official \
  --output reports/pit-feature-batch.json
~~~

The instrument list should be generated from a reviewed PIT security-master
snapshot rather than today's index constituents when materializing a historical
date. Export it from the PIT master first:

Use the security-master importer for a reviewed, dated vendor/exchange CSV,
then export a PIT instrument list and batch materialize adjusted bars/features.
The importer expects columns: exchange, symbol, effective_from, and either a
checksum-valid ISIN or a previously verified instrument_id. Optional fields
are issuer_id, series, listing_date, delisting_date, delisting_reason,
public_available_at, availability_uncertain, source_hash and revision_reason.
It preserves the original CSV, checks the exact security_master source
permission, and never guesses issuer or listing identity. An imported file
does not automatically become a complete or verified exchange universe.

~~~bash
quant-m2-data ingest-security-master \\
  --store-dir data/pit \\
  --security-master-csv data/vendor-security-master.csv \\
  --source-id vendor:pit:security-master \\
  --permission-cutoff 2026-12-18T01:00:00+00:00 \\
  --use backtest \\
  --confirm-authorized-use \\
  --output reports/security-master-import.json
~~~

~~~bash
quant-m2-data export-pit-universe \\
  --store-dir data/pit \\
  --exchange NSE \\
  --as-of-date 2024-01-02 \\
  --knowledge-cutoff 2024-01-02T20:00:00+05:30 \\
  --permission-cutoff 2024-01-02T20:00:00+05:30 \\
  --mode historical_public \\
  --use backtest \\
  --allowed-series EQ \\
  --minimum-listing-sessions 60 \\
  --data-grade reconstructed \\
  --calendar-sessions-csv data/nse-sessions-2023-2024.csv \\
  --calendar-source-id nse_calendar_2024 \\
  --calendar-grade verified_official \\
  --output data/pit-universe.csv \\
  --report-output reports/pit-universe.json
~~~

The exporter requires source-registry permissions for the security-master
revisions and exchange calendar. It filters by effective listing status,
series and minimum seasoning sessions. The output CSV is content-hashed and
the report records the exact source permission revision IDs. A
verified_exchange data grade requires operator attestation and is not
independently certified by the CLI.

Batch materialization does not train forecasts or create quote/restriction,
benchmark, tax or prepared-backtest inputs.

The following command builds adjusted bars and the five current feature
families for one instrument at the requested decision cutoff:

~~~bash
quant-m2-data materialize-features \
  --store-dir data/pit \
  --exchange NSE \
  --instrument-id 00000000-0000-0000-0000-000000000001 \
  --series EQ \
  --currency INR \
  --start-date 2023-01-02 \
  --as-of-date 2024-01-02 \
  --decision-cutoff 2024-01-02T20:00:00+05:30 \
  --permission-cutoff 2026-12-18T01:00:00+00:00 \
  --mode historical_public \
  --use backtest \
  --calendar-sessions-csv data/nse-sessions-2023-2024.csv \
  --calendar-source-id nse_calendar_2024 \
  --calendar-grade verified_official \
  --output reports/pit-features.json
~~~

Strict mode requires an explicit `session_date` calendar graded
verified-official and one eligible EOD bar per listed exchange session in the
requested interval. The grade is supplied by the operator; the CLI does not
authenticate the calendar, source issuer, or completeness of the session list.
`historical_public` excludes uncertain EOD/action timestamps and requires
publication-evidence hashes. `system_replay` instead uses the actual local
ingestion clock, which is suitable for replaying what this installation
possessed at a given time. These clocks must not be mixed.

The current materializer computes `momentum_12_1`,
`short_term_reversal_1m`, `realized_volatility_63`,
`average_daily_turnover_20`, and `price_vs_sma_50`, and stores the feature
revisions in the PIT feature store. It does **not** yet train or approve the
distributional forecaster, construct benchmark/return panels, compute the
full tax-on-sale estimates, or produce the multi-security prepared-session
bundle consumed by `quant-m2-backtest`.

## Fit and evaluate the frozen PIT forecaster

After producing a dataset bundle, fit the existing distributional forecaster
with three chronological, disjoint windows. The first window fits the point
model; the second builds the residual calibration pool; the third is a
held-out evaluation period. The forecaster enforces matured labels and
non-overlapping per-security label windows.

~~~bash
quant-m2-data fit-pit-forecaster \
  --dataset-json reports/pit-training-dataset.json \
  --training-cutoff 2019-01-01 \
  --evaluation-start 2021-01-01 \
  --evaluation-cutoff 2024-01-01 \
  --minimum-training-samples 30 \
  --minimum-residual-samples 100 \
  --minimum-evaluation-samples 100 \
  --ridge-alpha 1.0 \
  --model-output models/pit-distributional.json \
  --report-output reports/pit-forecast-evaluation.json
~~~

The command verifies the dataset bundle SHA-256 before parsing examples,
requires label provenance on every row, fits the frozen model, and writes a
private model artifact plus a separate evaluation report. The split dates
above are examples only: choose them before inspecting results, ensure all
three windows have sufficient matured examples, and reserve a later sealed
period for a final untouched check. Do not tune the split dates to improve
the metrics.

## Build forecasts from the PIT feature store

Once a frozen model has passed the required independent review process, the
`forecast-pit-session` command queries the five canonical feature revisions
for each requested instrument at one exact session cutoff. All requests in a
batch must share the same feature date and cutoff. The builder checks feature
version, effective date, availability clock, uncertainty flags and common
input-snapshot identity. It emits `DistributionalForecast` objects in the
paper-cycle bundle schema, with deterministic forecast and snapshot IDs and
the feature revision/source digests retained beside each forecast.

The caller must provide the out-of-distribution score, estimated round-trip
cost and duration distribution for every instrument. They are not inferred
from the five-feature ridge model. Data grade defaults to `unverified`;
setting `verified_pit` is an operator/reviewer assertion and must only be used
after the underlying source and timestamp evidence has been reviewed. A
reviewer approval file is optional for forecast generation, but without a
matching, post-evaluation attestation forecasts remain unapproved and
allocation-ineligible.

Example request (replace all IDs, dates and assumptions with reviewed inputs):

~~~json
{
  "schema_version": 1,
  "operation": "pit_forecast_session",
  "requests": [
    {
      "instrument_id": "00000000-0000-0000-0000-000000000001",
      "feature_as_of": "2026-02-02",
      "cutoff_at": "2026-02-02T17:00:00+05:30",
      "data_grade": "unverified",
      "out_of_distribution_score": "0.05",
      "estimated_round_trip_cost": "0.002",
      "duration": {
        "expected_sessions": "63",
        "q10_sessions": "21",
        "q50_sessions": "63",
        "q90_sessions": "126"
      }
    }
  ]
}
~~~

~~~bash
quant-m2-data forecast-pit-session \\
  --store-dir data/pit \
  --model-json models/pit-distributional.json \\
  --request-json configs/forecast-session-request.json \\
  --mode historical_public \\
  --output artifacts/forecasts/session-2026-02-02.json
~~~

For an independent reviewer attestation matching the exact model ID and
evaluation-report digest, add `--approval-json`. The command does not create
quotes, ADV, market restrictions, sector classifications, return panels,
benchmarks or tax estimates; those remain mandatory inputs to the prepared
historical-session bundle. The command does not promote a model or authorize
execution.

## Assemble the prepared historical backtest bundle

Prepare one market-input JSON document per decision session. It must use
`schema_version: 1` and `operation: "paper_session_market_inputs"`, and
contain the complete `paper_cycle` market fields except `forecasts`, plus
the exact `backtest_metadata` required by the canonical backtest. Quotes must
come from source-backed, decision-time bid/ask data; do not derive quotes from
daily closes. Include real ADV, source-attributed restrictions, sectors,
per-security tax estimates, PIT return panels and both benchmark return
references.

Create an assembly manifest beside the `market/` and `forecasts/` folders:

~~~json
{
  "schema_version": 1,
  "operation": "historical_backtest_assembly",
  "experiment": {
    "experiment_name": "preregistered-india-equity-study",
    "code_version": "REPLACE_WITH_EXACT_40_CHARACTER_GIT_SHA",
    "data_snapshot_id": "reviewed-source-snapshot-id",
    "random_seeds": {"scenario": 0}
  },
  "pre_registration": {
    "minimum_net_excess_return": "0.01",
    "maximum_drawdown": "0.20",
    "trial_budget": 6,
    "kill_rule": "Stop if drawdown exceeds the preregistered maximum.",
    "benchmark_id": "NIFTY_500_TRI"
  },
  "exchange_calendar": {
    "source_ref": "reviewed-exchange-calendar",
    "grade": "VERIFIED_OFFICIAL",
    "sha256": "REPLACE_WITH_SHA256_OF_CANONICAL_SESSION_ARRAY",
    "sessions": ["2025-01-02", "2025-01-03"]
  },
  "aum_levels": ["1000000", "5000000"],
  "cost_multipliers": ["1", "2", "3"],
  "sessions": [
    {
      "market_input": "market/2025-01-02.json",
      "forecast_result": "forecasts/2025-01-02.json"
    },
    {
      "market_input": "market/2025-01-03.json",
      "forecast_result": "forecasts/2025-01-03.json"
    }
  ]
}
~~~

The calendar and dates above are illustrative only. Replace them with the
complete, reviewed, chronological exchange-session list and recompute its
SHA-256 exactly as the `quant-m2-backtest` bundle loader specifies. All
manifest paths must be relative to the manifest directory and cannot escape
that directory.

Run assembly before the backtest:

~~~bash
quant-m2-assemble-backtest \\
  --manifest configs/historical-assembly.json \\
  --output artifacts/historical/prepared-bundle.json

quant-m2-backtest \\
  --bundle artifacts/historical/prepared-bundle.json \\
  --output artifacts/historical/report.json
~~~

The assembler joins the one-session forecast files to the separate market
inputs, requires the forecast output to declare reviewer approval and
allocation eligibility, requires `verified_pit` forecast grade, checks
session/cutoff and exact instrument coverage, retains source hashes, and
runs the canonical bundle validator atomically before writing. It also rejects
missing/duplicate forecast sources and manifest path traversal.

These checks validate the supplied artifacts' structure and stated evidence;
they do not cryptographically authenticate reviewer identity, source issuer,
licence, exchange data completeness, tax policy, benchmark source or quote
quality. Those remain independent operator/reviewer responsibilities. A
successfully assembled bundle is not evidence of profitability.


For sequential expanding-window checks, predeclare multiple chronological
windows in a JSON manifest:

~~~json
[
  {"training_cutoff":"2021-01-01","evaluation_start":"2022-01-01","evaluation_cutoff":"2023-01-01"},
  {"training_cutoff":"2022-01-01","evaluation_start":"2023-01-01","evaluation_cutoff":"2024-01-01"}
]
~~~

~~~bash
quant-m2-data walk-forward-pit-forecaster \
  --dataset-json reports/pit-training-dataset.json \
  --split-manifest-json configs/pit-walk-forward-folds.json \
  --model-output-dir artifacts/pit-walk-forward \
  --minimum-training-samples 30 \
  --minimum-residual-samples 100 \
  --minimum-evaluation-samples 100 \
  --report-output reports/pit-walk-forward.json
~~~

The command requires at least two folds, strictly increasing training cutoffs,
and non-overlapping OOS evaluation windows. Each later training cutoff must
fall inside the prior OOS window so matured prior outcomes can enter the next
expanding training/calibration history. It saves one model and report per
fold plus a combined manifest-hashed report. This is still forecast validation,
not a portfolio simulation or a strategy return backtest.

The report includes Brier score, interval coverage, pinball loss, expected
return MAE, quantile hit rates, and provenance digests. A completed fit is
not an approval: the artifact remains allocation-ineligible, reviewer
attestation is still required, and promotion/live execution are not performed.

## What is still upstream

The canonical command runs already materialized PIT sessions; it does not
transform raw EOD files into a complete backtest dataset. Before a real
historical simulation, data preparation must provide:

- Reviewed exchange sessions and a historically correct, delisted-inclusive
  instrument universe.
- Availability-aware instrument identity, listing/delisting and corporate
  action data, with verified split/bonus adjustment factors.
- Complete, source-backed quotes, ADV, volume, market restrictions and
  sector classifications at each historical decision cutoff.
- Complete PIT return panels and point-in-time benchmark returns (including
  NIFTY 500 TRI and the investable-universe benchmark).
- Chronologically trained and evaluated forecasts, with every label matured
  before the relevant training/evaluation cutoff. The fit and expanding
  walk-forward commands produce frozen model artifacts and reports; the
  `forecast-pit-session` command converts exact-cutoff PIT feature revisions
  into paper-compatible forecast objects; and `quant-m2-assemble-backtest`
  joins those outputs with separately sourced market inputs into a validated
  prepared-session bundle. Independent source/licence review, reviewer
  approval, evidence for duration/OOD/cost inputs and the completeness of
  quote/benchmark/tax/return-panel history remain separate.
- Tax-on-sale estimates and their effective-dated source/policy evidence.

The local importer archives raw EOD bars. The PIT materializer can produce
per-instrument adjusted bars and feature snapshots; the dataset builder joins
those snapshots to matured, provenance-hashed forward labels; and the
forecaster CLI can fit one frozen model or a sequential expanding-window
walk-forward series. These steps require publication evidence, corporate
actions, a reviewed calendar and an operator-supplied delisted-inclusive
instrument list. CanonicalHistoricalPipeline's raw query APIs remain raw-price
APIs; adjustment is performed by the separate PIT materializer. The new
assembler connects forecasts to prebuilt market inputs, but does not produce
benchmarks/return panels, complete market restrictions/sector/ADV data,
source-backed quotes or tax inputs.

No experiment should be run from the current public-report downloader alone.
It produces EOD report files, not historical bid/ask snapshots, a survivorship-
safe universe, corporate-action factors, complete PIT benchmark TR returns,
tax evidence or broker-specific transaction costs. The assembler and
backtester should remain blocked until the intake template's source-permission
and coverage evidence has been independently completed.

The default broker fee setup is marked unverified. The simulation assumes
zero-yield idle cash and the result excludes final statutory capital-gains-tax
settlement and terminal liquidation costs. These limitations are included in
the report.

A successful run means the requested grid completed without a trial failure.
It does not mean the strategy passed promotion review, is profitable, or is
ready for live capital. No live broker route is enabled.

## Scheduling

Historical simulations are manually launched with a frozen dataset and
pre-registration. CI runs on pushes and pull requests. The current paper
workflow is manual-dispatch and runs one supplied paper session; the
intraday scheduler is only an in-process checkpoint planner, not an operating
scheduled service. No cron is configured to launch historical simulations.
A persistent scheduler needs exchange-calendar awareness, missed-run
recovery, data-freshness gates and operational monitoring before automation.
